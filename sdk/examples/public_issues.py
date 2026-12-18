"""Run the installed public issue preview from the source checkout."""

from agentspore_sdk.public_issues import discover, main

__all__ = ["discover", "main"]

if __name__ == "__main__":
    main()
