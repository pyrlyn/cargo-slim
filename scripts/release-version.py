"""Print the next stable Cargo Slim version from a list of Git tags."""
import re
import sys

def next_version(tags, bump):
    found = []
    for tag in tags:
        match = re.fullmatch(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", tag.strip())
        if match:
            found.append(tuple(int(part) for part in match.groups()))
    parts = list(max(found, default=(0, 0, 0)))
    idx = ("major", "minor", "patch").index(bump)
    parts[idx] += 1
    parts[idx + 1:] = [0] * (2 - idx)
    return ".".join(map(str, parts))

if __name__ == "__main__":
    print(next_version(sys.stdin, sys.argv[1]))
