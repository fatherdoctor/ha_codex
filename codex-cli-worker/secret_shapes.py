# Twins: parlor_room/secret_shapes.py and codex-cli-worker/secret_shapes.py
# Adapted from parlor-room, parlor_room/masking.py, release/v0.5 (MIT).
# MIT License
#
# Copyright (c) 2026 the Parlor Room contributors
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import re

# A complete token can occupy a whole transcript detail. At the bound, require
# the end of the tail so a replacement never creates a new edge inside it.
MAX_PART = 256 * 1024

# Word edge, JSON escape (\\n, \\t, \\r, \\b, \\f, \\uXXXX), or stripped CSI color tail ([31m, [01;31m, [K).
_EDGE = rf"(\\(?:[ntrbf]|u[0-9a-fA-F]{{4}})|\[[0-9;]{{0,{MAX_PART}}}+[mK]|(?<!\w))"

_SHAPES = (
    # GitHub stateless app installation tokens (ghs_APPID_JWT), before the shorter ghs_ shape below:
    # https://github.blog/changelog/2026-05-15-github-app-installation-tokens-per-request-override-header
    # The short limits on the app ID and the JWT header keep near misses cheap.
    rf"ghs_[A-Za-z0-9]{{1,40}}+_eyJ[A-Za-z0-9_-]{{4,1024}}+"
    rf"\.eyJ[A-Za-z0-9_-]{{4,{MAX_PART}}}+\.[A-Za-z0-9_-]{{8,{MAX_PART}}}+(?![A-Za-z0-9_-])",
    # GitHub classic, OAuth, app, refresh, and fine-grained tokens:
    # https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/about-authentication-to-github
    rf"gh[pousr]_[A-Za-z0-9_]{{30,{MAX_PART}}}+(?![A-Za-z0-9_])",
    rf"github_pat_[A-Za-z0-9_]{{20,{MAX_PART}}}+(?![A-Za-z0-9_])",
    # GitLab personal access tokens:
    # https://docs.gitlab.com/security/tokens/
    rf"glpat-[A-Za-z0-9_-]{{20,{MAX_PART}}}+(?![A-Za-z0-9_-])",
    # Slack API tokens (xoxb-, xoxp-, xoxa-, xoxr-, xoxs-, etc.):
    # https://api.slack.com/authentication/token-types
    rf"xox[A-Za-z]-[A-Za-z0-9-]{{10,{MAX_PART}}}+(?![A-Za-z0-9-])",
    # Anthropic API keys:
    # https://docs.anthropic.com/en/api/getting-started
    rf"sk-ant-[A-Za-z0-9_-]{{20,{MAX_PART}}}+(?![A-Za-z0-9_-])",
    # OpenAI project and legacy secret keys:
    # https://platform.openai.com/docs/api-reference/authentication
    rf"sk-proj-[A-Za-z0-9_-]{{20,{MAX_PART}}}+(?![A-Za-z0-9_-])",
    rf"sk-[A-Za-z0-9_-]{{32,{MAX_PART}}}+(?![A-Za-z0-9_-])",
    # Google API keys:
    # https://cloud.google.com/docs/authentication/api-keys
    rf"AIza[A-Za-z0-9_-]{{32,{MAX_PART}}}+(?![A-Za-z0-9_-])",
    # AWS IAM access key IDs (long-term AKIA, temporary ASIA):
    # https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_identifiers.html
    r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])",
    # Stripe live secret and restricted keys:
    # https://docs.stripe.com/keys
    rf"(?:sk|rk)_live_[A-Za-z0-9]{{24,{MAX_PART}}}+(?![A-Za-z0-9])",
    # npm access tokens:
    # https://docs.npmjs.com/about-access-tokens
    rf"npm_[A-Za-z0-9]{{30,{MAX_PART}}}+(?![A-Za-z0-9])",
    # PyPI API tokens:
    # https://pypi.org/help/#apitoken
    rf"pypi-[A-Za-z0-9_-]{{32,{MAX_PART}}}+(?![A-Za-z0-9_-])",
    # Hugging Face access tokens:
    # https://huggingface.co/docs/hub/security-tokens
    rf"hf_[A-Za-z0-9]{{30,{MAX_PART}}}+(?![A-Za-z0-9])",
)

# JSON Web Tokens (three dot-separated base64url parts, first two starting with eyJ):
# https://datatracker.ietf.org/doc/html/rfc7519
JWT_PART = re.compile(rf"[A-Za-z0-9_-]{{1,{MAX_PART}}}+")
JWT_SUFFIX = re.compile(
    rf"\.eyJ[A-Za-z0-9_-]{{4,{MAX_PART}}}+\.[A-Za-z0-9_-]{{8,{MAX_PART}}}+(?![A-Za-z0-9_-])"
)

# Two shapes are found directly after a letter, a digit or "_" too.
# glpat-, ghs_, sk-ant- and all other shapes keep the word edge: ordinary words can make them.
# The other shapes still need a word edge, also in text from another site.
# The tails have no upper limit: a tail that is too long would fail at each prefix inside it, and cost
# quadratic time.
_SHAPES_WITHOUT_EDGE = (
    # A "_" behind the tail means a snake_case name.
    r"gh[pour]_[A-Za-z0-9]{36,}+(?!_)",
    # The full form only: 22 letters and digits, "_", and 59 or more letters and digits.
    r"github_pat_[A-Za-z0-9]{22}_[A-Za-z0-9]{59,}+",
)
TOKEN_RE = re.compile(
    _EDGE + r"(?:" + "|".join(_SHAPES) + r"|(?P<jwt>eyJ))|" + "|".join(_SHAPES_WITHOUT_EDGE)
)
