"""Compatibility entry point for existing callers."""
from voice_agent.infrastructure.persistence.storage import PostgresConnection, connection

__all__ = ['PostgresConnection', 'connection']
