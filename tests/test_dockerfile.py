"""The recipe of the image."""

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parent.parent / 'Dockerfile'


def test_the_image_starts_from_the_alpine_release_python_was_built_on():
    text = DOCKERFILE.read_text()
    built = re.search(r'^FROM .*python:[\d.]+-alpine([\d.]+)(?:@\S+)? AS python$', text, re.M)
    runtime = re.search(r'^FROM .*alpine:([\d.]+)(?:@\S+)? AS runtime$', text, re.M)
    assert built, 'no python:<version>-alpine<release> stage named python'
    assert runtime, 'no alpine:<release> stage named runtime'
    # Dependabot raises only the runtime, the Python stage is raised by hand
    assert built[1] == runtime[1], f'Python is built on Alpine {built[1]}, the image starts from {runtime[1]}: raise both'
