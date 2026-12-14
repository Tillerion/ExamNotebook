"""Browser-side policy for documents that run untrusted interactive content."""

import json


def document_policy_bootstrap(policy: str) -> str:
    """Install a fixed CSP before interactive content, even when a filter rewrites tags."""
    encoded = json.dumps(policy).replace("<", "\\u003c")
    return (
        '<script data-sn-document-policy="1">'
        '(function(){'
        'var policy=document.createElement("meta");'
        'policy.httpEquiv="Content-Security-Policy";'
        f'policy.content={encoded};'
        'document.head.appendChild(policy);'
        '})();'
        '</script>'
    )
