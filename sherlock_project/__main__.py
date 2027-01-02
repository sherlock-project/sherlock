#! /usr/bin/env python3

"""
Sherlock: Find Usernames Across Social Networks Module

This module contains the main logic to search for usernames at social
networks.
"""

import sys

MIN_PYTHON = (3, 11)


if __name__ == "__main__":
    if sys.version_info < MIN_PYTHON:
        required_version = ".".join(map(str, MIN_PYTHON))
        python_version = sys.version.split()[0]
        print(
            f"Sherlock requires Python {required_version}+\n"
            f"You are using Python {python_version}, which is not supported by Sherlock."
        )
        sys.exit(1)

    from sherlock_project import sherlock
    sherlock.main()
