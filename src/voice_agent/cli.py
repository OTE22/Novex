"""Compatibility entry point for existing callers."""
from voice_agent.presentation.cli.commands import client_request, main, parser

__all__ = ['client_request', 'main', 'parser']

if __name__ == "__main__":
    main()
