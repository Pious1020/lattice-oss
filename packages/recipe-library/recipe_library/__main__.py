"""Allow ``python -m recipe_library`` to run the package CLI."""

from .cli import main


raise SystemExit(main())
