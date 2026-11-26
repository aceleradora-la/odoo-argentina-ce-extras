import socket
from http.client import RemoteDisconnected
from xml.parsers.expat import ExpatError

from odoo.tests.common import BaseCase, tagged

from ..arca_availability import (
    FRIENDLY_FLAG,
    CircuitBreaker,
    describe,
    find_cause,
    is_arca_unavailable,
)


def pyafipws_style_error():
    """Reproduce lo que levanta pyafipws en Python 3 cuando ARCA corta la
    conexión: su decorador hace ``e[0]`` sobre el error de socket."""
    try:
        try:
            raise RemoteDisconnected("Remote end closed connection without response")
        except OSError as e:
            e[0]  # pylint: disable=pointless-statement
    except TypeError as error:
        return error
    raise AssertionError("se esperaba TypeError")


@tagged("post_install", "-at_install")
class TestArcaAvailability(BaseCase):
    def test_pyafipws_masked_error_is_detected(self):
        error = pyafipws_style_error()
        self.assertIsInstance(error, TypeError)
        self.assertTrue(is_arca_unavailable(error))
        self.assertIsInstance(find_cause(error), RemoteDisconnected)
        self.assertEqual(
            describe(error),
            "RemoteDisconnected: Remote end closed connection without response",
        )

    def test_plain_network_errors(self):
        for error in (
            socket.timeout("The read operation timed out"),
            ConnectionResetError(104, "Connection reset by peer"),
            ConnectionRefusedError(111, "Connection refused"),
            socket.gaierror(-2, "Name or service not known"),
            ExpatError("mismatched tag: line 6, column 2"),
            OSError(113, "No route to host"),
        ):
            self.assertTrue(is_arca_unavailable(error), repr(error))

    def test_wrapped_in_other_exception(self):
        try:
            try:
                raise socket.timeout("timed out")
            except Exception as inner:
                raise RuntimeError("There was a connection problem to AFIP") from inner
        except RuntimeError as error:
            self.assertTrue(is_arca_unavailable(error))

    def test_message_only(self):
        # pyafipws a veces deja solo el texto, sin la excepción original
        self.assertTrue(is_arca_unavailable(Exception("ValueError: The read operation timed out")))
        self.assertTrue(is_arca_unavailable(Exception("503 Service Unavailable")))

    def test_http_library_errors_by_name(self):
        """requests / urllib3 / zeep (los usa l10n_ar_fiscal_ws) se reconocen
        sin importarlos."""

        def fake(module, name):
            return type(name, (Exception,), {"__module__": module})("boom")

        self.assertTrue(is_arca_unavailable(fake("requests.exceptions", "ConnectionError")))
        self.assertTrue(is_arca_unavailable(fake("requests.exceptions", "ReadTimeout")))
        self.assertTrue(is_arca_unavailable(fake("urllib3.exceptions", "MaxRetryError")))
        self.assertTrue(is_arca_unavailable(fake("zeep.exceptions", "XMLSyntaxError")))
        self.assertFalse(is_arca_unavailable(fake("requests.exceptions", "InvalidURL")))
        self.assertFalse(is_arca_unavailable(fake("zeep.exceptions", "Fault")))

        bad_gateway = fake("zeep.exceptions", "TransportError")
        bad_gateway.status_code = 502
        self.assertTrue(is_arca_unavailable(bad_gateway))
        not_found = fake("zeep.exceptions", "TransportError")
        not_found.status_code = 404
        self.assertFalse(is_arca_unavailable(not_found))

    def test_business_errors_are_not_outages(self):
        for error in (
            ValueError("invalid literal for int() with base 10: ''"),
            KeyError("ResultGet"),
            Exception("ns1:cms.cert.expired: Certificado expirado"),
            FileNotFoundError(2, "No such file or directory"),
            PermissionError(13, "Permission denied"),
            TypeError("'NoneType' object is not subscriptable"),
        ):
            self.assertFalse(is_arca_unavailable(error), repr(error))

    def test_friendly_flag(self):
        error = Exception("ya armado")
        setattr(error, FRIENDLY_FLAG, True)
        self.assertTrue(is_arca_unavailable(error))

    def test_describe_is_bounded(self):
        text = describe(socket.timeout("x" * 1000))
        self.assertLessEqual(len(text), 300)

    def test_circuit_breaker(self):
        now = [100.0]
        breaker = CircuitBreaker(clock=lambda: now[0])
        self.assertFalse(breaker.is_open("a"))
        breaker.trip("a", 60)
        self.assertTrue(breaker.is_open("a"))
        self.assertFalse(breaker.is_open("b"))
        now[0] += 59
        self.assertTrue(breaker.is_open("a"))
        now[0] += 1
        self.assertFalse(breaker.is_open("a"))

        breaker.trip("a", 60)
        breaker.reset("a")
        self.assertFalse(breaker.is_open("a"))

        breaker.trip("a", 0)  # 0 = memoria desactivada
        self.assertFalse(breaker.is_open("a"))
