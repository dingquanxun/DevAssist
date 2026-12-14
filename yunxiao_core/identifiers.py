"""Projex resource identifiers and work item numbers."""

import re


RESOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
SERIAL_NUMBER = re.compile(r"[A-Za-z][A-Za-z0-9_]*-[0-9]+\Z")
