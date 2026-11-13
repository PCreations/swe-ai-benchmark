"""Stand-in browser used via $BROWSER: appends the opened URL to a file."""

import sys

if __name__ == "__main__":
    with open(sys.argv[1], "a", encoding="utf-8") as f:
        f.write(sys.argv[2] + "\n")
