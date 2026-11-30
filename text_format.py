"""Match format arguments and links before substituting localized UI text."""

import re


_TOKEN = re.compile(
    r"\{[^{}\r\n]+\}|%(?:\d+\$)?[-+0 #]*\d*(?:\.\d+)?[diuoxXfFeEgGaAcspn]|"
    r"</?[A-Za-z][^>\r\n]*>|https?://[^\s<>]+"
)


def signature(text):
    tokens = _TOKEN.findall(text)
    # Named or numbered arguments can move in a translation. Implicit printf
    # arguments and rich text nesting must keep their order.
    ordered = [token for token in tokens if token.startswith("<") or
               (token.startswith("%") and "$" not in token)]
    return sorted(tokens), ordered
