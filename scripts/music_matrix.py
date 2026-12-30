"""Reproduce the *simulated* per-device matrix. Zero network, audio and account access."""

import json

from byte.music.simulator import matrix

if __name__ == "__main__":
    print(json.dumps(matrix(), indent=2))
