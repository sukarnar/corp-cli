"""Decides which emails of one CSV file exist in another. Replace this with your own code."""

import argparse
import csv


def emails(path: str) -> list[str]:
    """The values of the column named email, in upper or lower case."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        column = next((c for c in reader.fieldnames or [] if c.strip().lower() == "email"), None)
        if column is None:
            raise ValueError(f"{path} has no column named email")
        return [value for row in reader if (value := (row[column] or "").strip())]


def compare(source: str, target: str) -> dict[str, str]:
    """YES or NO for each source email. Upper and lower case make no difference."""
    known = {email.lower() for email in emails(target)}
    return {email: "YES" if email.lower() in known else "NO" for email in emails(source)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    for email, answer in compare(args.source, args.target).items():
        print(f"{email}: {answer}")


if __name__ == "__main__":
    main()
