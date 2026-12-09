import argparse
import re
import sys
import unicodedata


def slugify(text, max_length=None):
    normalized = unicodedata.normalize("NFKD", str(text or ""))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    if max_length is not None and max_length > 0:
        slug = slug[:max_length].rstrip("-")
    return slug


def main(argv=None):
    parser = argparse.ArgumentParser(prog="slugify")
    parser.add_argument("text", nargs="?", default="")
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--max-length", type=int, default=None)
    args = parser.parse_args(argv)
    raw = sys.stdin.read() if args.stdin else args.text
    print(slugify(raw, max_length=args.max_length))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
