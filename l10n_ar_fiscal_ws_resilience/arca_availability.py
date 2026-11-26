"""Detección de caídas de ARCA.

Python puro, sin dependencias de Odoo, para poder probarlo aislado.

Hay dos piezas:

* ``is_arca_unavailable`` decide si una excepción significa "ARCA no responde"
  (corte de red, timeout, respuesta que no es XML) y no un error propio de la
  operación (certificado vencido, comprobante rechazado, etc.).
* ``CircuitBreaker`` recuerda por un rato que ARCA no respondió, para que las
  lecturas que no son imprescindibles no esperen un timeout cada vez.
"""

import errno
import http.client
import socket
import ssl
import time
from xml.parsers.expat import ExpatError

# Atributo con el que se marca el UserError amigable ya armado, para no
# volver a envolverlo si pasa por otra capa.
FRIENDLY_FLAG = "l10n_ar_arca_unavailable"

_NETWORK_ERRORS = (
    ConnectionError,  # reset, refused, aborted, broken pipe
    TimeoutError,
    socket.timeout,
    socket.gaierror,  # DNS
    socket.herror,
    ssl.SSLError,
    http.client.HTTPException,  # RemoteDisconnected, BadStatusLine, IncompleteRead
    ExpatError,  # ARCA devolvió una página HTML de error en vez de XML
)

_NETWORK_ERRNOS = {
    getattr(errno, name)
    for name in (
        "ENETUNREACH",
        "ENETDOWN",
        "EHOSTUNREACH",
        "EHOSTDOWN",
        "ETIMEDOUT",
        "ECONNREFUSED",
        "ECONNRESET",
        "ECONNABORTED",
        "EPIPE",
    )
    if hasattr(errno, name)
} | {10053, 10054, 10060, 10061, 10065}  # equivalentes Winsock

_REQUESTS_NETWORK_ERRORS = {
    "ConnectionError",
    "ConnectTimeout",
    "ReadTimeout",
    "Timeout",
    "SSLError",
    "ProxyError",
    "ChunkedEncodingError",
    "ContentDecodingError",
    "RetryError",
}

# Para excepciones que llegan sin la causa original encadenada (por ejemplo
# cuando pyafipws solo deja el texto en ``Excepcion``).
_MESSAGE_MARKERS = (
    "timed out",
    "connection reset",
    "connection refused",
    "connection aborted",
    "remote end closed",
    "name or service not known",
    "temporary failure in name resolution",
    "no route to host",
    "network is unreachable",
    "conexión reinicializada",
    "service unavailable",
    "bad gateway",
    "gateway time-out",
    "gateway timeout",
    "sslhandshakeerror",
    "mismatched tag",
    "expaterror",
)

_MAX_CHAIN = 12


def iter_chain(error):
    """La excepción y las que la originaron (``__cause__`` / ``__context__``)."""
    seen = set()
    while error is not None and id(error) not in seen and len(seen) < _MAX_CHAIN:
        seen.add(id(error))
        yield error
        error = error.__cause__ or error.__context__


def _is_network_error(error):
    if getattr(error, FRIENDLY_FLAG, False):
        return True
    if isinstance(error, _NETWORK_ERRORS):
        return True
    if isinstance(error, OSError) and error.errno in _NETWORK_ERRNOS:
        return True
    # Errores propios de las librerías HTTP/SOAP, reconocidos por nombre para
    # no depender de cuál esté instalada (pyafipws usa httplib2; zeep usa
    # requests/urllib3).
    library = type(error).__module__.split(".")[0]
    name = type(error).__name__
    if library in ("httplib2", "urllib3"):
        return True
    if library == "requests":
        return name in _REQUESTS_NETWORK_ERRORS
    if library == "zeep":
        if name == "XMLSyntaxError":  # respondió HTML en vez de XML
            return True
        if name == "TransportError":  # respuesta HTTP que no es SOAP
            status = getattr(error, "status_code", 0) or 0
            return status == 0 or status >= 500
    return False


def _has_marker(error):
    text = str(error).lower()
    return any(marker in text for marker in _MESSAGE_MARKERS)


def find_cause(error):
    """La excepción de la cadena que delata la caída, o ``None``.

    pyafipws en Python 3 tapa el error real: su decorador hace ``e[0]`` sobre
    el ``socket.error`` y termina levantando ``TypeError: ... is not
    subscriptable``. El error de red queda en ``__context__``, por eso hay que
    recorrer la cadena completa.
    """
    chain = list(iter_chain(error))
    for link in chain:
        if _is_network_error(link):
            return link
    for link in chain:
        if _has_marker(link):
            return link
    return None


def is_arca_unavailable(error):
    return find_cause(error) is not None


def describe(error, limit=300):
    """Texto corto del error de fondo, para mostrar como detalle técnico."""
    cause = find_cause(error) or error
    text = "%s: %s" % (type(cause).__name__, cause)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class CircuitBreaker:
    """Memoria por proceso de "este servicio no respondió hace instantes".

    Cada worker de Odoo aprende por su cuenta; alcanza, porque lo único que
    evita es repetir un timeout en lecturas que tienen alternativa local.
    """

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._open_until = {}

    def trip(self, key, seconds):
        if seconds > 0:
            self._open_until[key] = self._clock() + seconds

    def is_open(self, key):
        until = self._open_until.get(key)
        if until is None:
            return False
        if self._clock() >= until:
            self._open_until.pop(key, None)
            return False
        return True

    def reset(self, key=None):
        if key is None:
            self._open_until.clear()
        else:
            self._open_until.pop(key, None)


BREAKER = CircuitBreaker()
