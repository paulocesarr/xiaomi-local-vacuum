"""Errors with fixed, safe messages: they never contain URLs, addresses, ids or tokens."""


class VacuumError(Exception):
    """Base error of the client."""


class CloudError(VacuumError):
    """The Xiaomi cloud could not be used."""


class AuthError(CloudError):
    """The cloud session is no longer accepted, so the user has to sign in again."""


class MapError(VacuumError):
    """A downloaded map could not be understood."""


class LocalError(VacuumError):
    """The robot could not be reached or understood on the local network."""
