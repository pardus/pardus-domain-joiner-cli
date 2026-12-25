import toml
import os

HOME = os.path.expanduser("~")
XDG_CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
USER_PROFILE_PATH = os.path.join(XDG_CONFIG_HOME, "pardus-domain-joiner.toml")

DEFAULT_TOML_CONTENT = """
domain = ""
username = ""
organizational_unit = ""
connection_type = "sssd"
"""


def read_config():
    config = toml.loads(DEFAULT_TOML_CONTENT)

    try:
        user_config = toml.load(USER_PROFILE_PATH)
    except Exception:
        return config

    # The file can be edited by hand. Only known keys with text values are
    # used, the rest keeps its default.
    for key in config:
        if isinstance(user_config.get(key), str):
            config[key] = user_config[key]

    return config


def save_config(config):
    os.makedirs(XDG_CONFIG_HOME, exist_ok=True)

    # The file holds the account and domain names, other users don't need it
    fd = os.open(USER_PROFILE_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        toml.dump(config, f)
