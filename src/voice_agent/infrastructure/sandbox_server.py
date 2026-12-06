"""Compatibility entry point for existing callers."""
from voice_agent.infrastructure.sandbox.server import SandboxJobs, docker_run, main, modal_run

__all__ = ['SandboxJobs', 'docker_run', 'main', 'modal_run']

if __name__ == "__main__":
    main()
