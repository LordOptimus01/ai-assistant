import fnmatch
from pathlib import Path

BLOCKED_DIR_NAMES = {
    ".ssh", ".aws", ".gnupg", ".kube", ".azure", ".docker",
    "gcloud", "credential manager", "vault", "wallets",
}

BLOCKED_PATH_SUBSTRINGS = (
    "appdata/local/google/chrome/user data",
    "appdata/local/microsoft/edge/user data",
    "appdata/local/bravesoftware/brave-browser/user data",
    "appdata/roaming/mozilla/firefox/profiles",
    "windows/system32/config",
)

BLOCKED_EXACT_NAMES = {
    ".env", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "credentials.json", "token.json", "secrets.json", "secrets.yaml",
    "secrets.yml", ".netrc", ".pypirc", ".npmrc", ".git-credentials",
    "known_hosts", "wallet.dat",
}

BLOCKED_GLOBS = (
    ".env.*",
    "client_secret*.json",
    "*_secret*.json",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    "*.jks",
    "*.kdbx",
    "*.ppk",
)


def is_safe_read_path(path_str: str) -> tuple[bool, str]:
    """Return (allowed, reason). Blocks credential folders, browser profiles, and secret files."""
    if not path_str or not path_str.strip():
        return False, "Empty file path."

    resolved = Path(path_str).expanduser().resolve(strict=False)
    normalized = resolved.as_posix().lower()
    parts_lower = {part.lower() for part in resolved.parts}
    name_lower = resolved.name.lower()

    # 1. Blocked directory segments (e.g. .ssh, .aws, .gnupg)
    hit_dir = parts_lower.intersection(BLOCKED_DIR_NAMES)
    if hit_dir:
        return False, f"Blocked for security: reading inside '{next(iter(hit_dir))}' is not allowed."

    # 2. Blocked browser/OS credential paths
    for sub in BLOCKED_PATH_SUBSTRINGS:
        if sub in normalized:
            return False, "Blocked for security: browser profiles and system credential stores cannot be read."

    # 3. Blocked secret filenames and key extensions
    if name_lower in BLOCKED_EXACT_NAMES or any(fnmatch.fnmatch(name_lower, pat) for pat in BLOCKED_GLOBS):
        return False, f"Blocked for security: secret/credential file '{resolved.name}' cannot be read."

    return True, "OK"