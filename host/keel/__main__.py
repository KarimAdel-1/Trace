"""Allow ``python -m keel ...`` as an alias for the ``keel`` console script."""

import sys

from keel.cli import main

if __name__ == "__main__":
    sys.exit(main())
