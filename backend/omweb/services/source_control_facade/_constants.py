# backend/omweb/services/source_control_facade/_constants.py
"""
Module-level constants for the Source Control facade package.

These constants were originally defined at the top of the monolithic
``source_control_facade.py`` module. They are extracted here as part
of a mechanical, behaviour-preserving split. Every value, type
annotation, and explanatory comment is preserved verbatim.

Consumer modules import the specific constants they need:

    from .._constants import (
        _DEFAULT_OAUTH_REDIRECT,
        _CONNECTIONS_FILE_NAME,
        ...
    )
"""

from __future__ import annotations

from ._imports import ProviderId


#: Default OAuth redirect URI. Used only when the caller does not
#: supply one. Matches the loopback-only policy enforced by the OAuth
#: coordinator.
_DEFAULT_OAUTH_REDIRECT = "http://127.0.0.1:8765/oauth/callback"

#: Name of the facade-private connection index file. This file
#: contains only non-secret metadata (provider, account ID, base URL,
#: username); tokens live in the OS credential vault.
_CONNECTIONS_FILE_NAME = "connections.json"

#: Name of the file that stores the user-provided OAuth Client IDs.
#: Client Secrets are NEVER stored here; they go to the OS Vault.
_PROVIDER_CONFIG_FILE_NAME = "provider_configs.json"

#: Maximum number of bytes returned to the UI when reading a file.
#: This is a byte budget, NOT a character budget: multi-byte UTF-8
#: sequences must be counted correctly to honor the caller's intent.
_MAX_FILE_CONTENT_BYTES = 100_000

#: Maximum number of diff sample lines returned to the UI.
_MAX_DIFF_SAMPLE_LINES = 500


#: Providers whose pull-request operations are currently wired to
#: the facade. GitLab and Bitbucket adapters exist for read/branch/
#: push operations but do not expose the merge/review endpoints
#: through the facade yet. Adding a provider here requires (a) a
#: `providers/<name>/pull_requests.py` and `reviews.py` with the
#: same public surface, and (b) updating `_get_github_pr_service`
#: / `_get_github_reviews_service` to dispatch on the provider.
_PR_CAPABLE_PROVIDERS: frozenset[ProviderId] = frozenset({ProviderId.GITHUB})
