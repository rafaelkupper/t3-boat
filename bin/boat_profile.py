"""Check the personal proxy, selected subscription and private workspace."""

from dataclasses import dataclass

PROVIDERS = {"chatgpt-subscription": "codex", "claude-subscription": "claudeAgent"}
PRIVATE_FLAGS = ("passGithub", "passSandboxCredentials", "passSecrets")


@dataclass(frozen=True)
class Profile:
    name: str
    id: str
    version: int
    credential: str
    provider: str


def valid_id(value):
    return isinstance(value, str) and value.strip() == value and value and value.isprintable()


def named(items, name, kind):
    if not isinstance(items, list) or any(
        not isinstance(item, dict) or not valid_id(item.get("name")) for item in items
    ):
        raise RuntimeError(f"Invalid Boat {kind} list.")
    matches = [item for item in items if item["name"] == name]
    if len(matches) != 1 or matches[0].get("isDefault") is not False:
        raise RuntimeError(f"Expected one non-default {kind} named {name}.")
    return matches[0]


def check_account(accounts, credential):
    if accounts == {}:
        return
    if not isinstance(accounts, dict) or set(accounts) != {credential}:
        raise RuntimeError("Unexpected accounts in the selected profile.")
    records = accounts[credential]
    if not isinstance(records, list) or len(records) != 1:
        raise RuntimeError("Use a dedicated profile with a single active account.")
    record = records[0]
    if (
        not isinstance(record, dict)
        or record.get("active") is not True
        or record.get("expired", False) is not False
        or record.get("expiredAt") is not None
        or record.get("status") not in (None, "active", "ok", "valid", "connected")
    ):
        raise RuntimeError("Check the subscription sign-in in Boat's Agents & Proxying tab.")


def checked_version(environments, name, profile_id):
    env = named(environments, name, "environment")
    version = env.get("latestVersionNumber")
    effective = env.get("effective")
    if (
        type(version) is not int
        or version <= 0
        or env.get("credentialProfileId") != profile_id
        or env.get("safeForThirdParties") is not True
        or env.get("proxyAiCredentials") is not True
        or not isinstance(effective, dict)
        or any(effective.get(k) is not False for k in PRIVATE_FLAGS)
    ):
        raise RuntimeError("Require a safe environment bound to this profile with only proxied AI access.")
    return version


def owned_profile(boat):

    def read(*args):
        data = boat(*args)
        if (
            not isinstance(data, dict)
            or data.get("ok", True) is not True
            or data.get("success", True) is not True
            or data.get("error") is not None
        ):
            raise RuntimeError(f"Invalid response from boat {' '.join(args)}.")
        return data

    proxy = read("ai", "proxy")
    if (
        proxy.get("org") is not False
        or proxy.get("enabled") is not True
        or not valid_id(proxy.get("accountId"))
    ):
        raise RuntimeError("The personal Boat AI proxy must be enabled.")
    if read("key", "status").get("enabled") is not False:
        raise RuntimeError("This launcher requires a proxy profile without customer-held keys.")

    rows = read("ai", "profiles").get("profiles")
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise RuntimeError("Invalid Boat profile list.")
    matches = [r for r in rows if r.get("isDefault") is True and r.get("name") == "default"]
    if len(matches) != 1:
        raise RuntimeError("Expected one personal default Boat profile.")
    row = matches[0]
    owner = row.get("owner")
    if (
        not valid_id(row.get("id"))
        or row.get("canManage") is not True
        or not isinstance(owner, dict)
        or owner.get("kind") != "personal"
        or owner.get("id") != proxy["accountId"]
        or owner.get("aiProxyEnabled") is not True
    ):
        raise RuntimeError("The profile must belong to the active personal proxy account.")
    return row, read


def panel_profile(boat, provider):
    """Select the owner's existing subscription without changing the profile."""
    row, read = owned_profile(boat)
    credential = next((key for key, driver in PROVIDERS.items() if driver == provider), None)
    connected = row.get("connected")
    if (
        not credential or not isinstance(connected, list) or credential not in connected
        or any(key not in PROVIDERS for key in connected)
        or len(connected) != len(set(connected)) or row.get("customApis") != []
    ):
        raise RuntimeError("Expected the selected subscription and no API keys in the personal profile.")
    data = read("ai", "accounts", credential, "--profile", row["id"])
    if data.get("profileId") != row["id"] or data.get("credential") != credential:
        raise RuntimeError("The selected subscription does not belong to this profile.")
    check_account({credential: data.get("accounts")}, credential)
    return row["id"], credential


def panel_environment(boat, name, environment_id, profile_id):
    env = named(boat("env", "list")["environments"], name, "environment")
    version = checked_version([env], name, profile_id)
    if (
        env.get("id") != environment_id or version != 2
        or not empty_workspace(env)
    ):
        raise RuntimeError("The temporary Boat environment changed or contains private data.")
    return version


def empty_workspace(env):
    flags = env.get("effective")
    return (
        env.get("safeForThirdParties") is True and isinstance(flags, dict)
        and all(flags.get(key) is False for key in (*PRIVATE_FLAGS, "passAgentsCredentials"))
        and all(value is False for value in flags.values())
        and not env.get("variables") and not env.get("secretFiles") and not env.get("selectedRepositories")
    )
