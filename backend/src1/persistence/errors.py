"""Persistence-specific application errors."""


class PersistenceUnavailableError(RuntimeError):
    """Report a SQLite resource that cannot be opened or initialized."""

    def __init__(
        self,
        *,
        database: str,
        operation: str,
        reason: str,
    ) -> None:
        """Build a bounded, credential-free persistence error."""
        self.database = database
        self.operation = operation
        self.reason = reason
        super().__init__(
            "SQLite persistence unavailable: "
            f"database={database}, operation={operation}, reason={reason}"
        )
