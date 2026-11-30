import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from release_dispatch import publish  # noqa: E402

if __name__ == '__main__':
    sys.exit(publish.main())
