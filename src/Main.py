#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import getpass
import os
import signal
import sys

import ldap
import managers.ConfigManager as ConfigManager
from pardus_domain_joiner import domain_operations
from pardus_domain_joiner import domain_joiner_ldap
from pardus_domain_joiner import logger

import locale
from locale import gettext as _

# Development: ../locale, Production: /usr/share/locale
localedir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '../locale')
if not os.path.exists(localedir):
    localedir = '/usr/share/locale'

SYSTEM_LANGUAGE = os.environ.get("LANG")
try:
    locale.setlocale(locale.LC_ALL, os.environ.get("LANG"))
except locale.Error:
    # LANG can name a locale that is not generated on this system
    pass

locale.bindtextdomain('pardus-domain-joiner-cli', localedir)
locale.textdomain('pardus-domain-joiner-cli')

logger = logger.get_logger("pardus_domain_joiner_cli")


error_patterns = {
    "ou_errors": {
        "The organizational unit does not exist": _("Invalid organizational unit!"),
        "Couldn't lookup computer container": _("Invalid organizational unit!"),
        "failed to precreate account in ou": _("Invalid organizational unit!"),
        "but is not in the desired organizational unit": _("Invalid organizational unit!")
    },
    "auth_errors": {
        "Preauthentication failed": _("Preauthentication failed!"),
        "not found in Kerberos database": _("Preauthentication failed!"),
        "The attempted logon is invalid": _("Preauthentication failed!")
    },
    "other": {
        "\"workgroup\" set to '',": 
        _("Warning: Workgroup is empty. You can set it using the --workgroup parameter.")
    }
}


class Model:
    domain = ""
    computer_name = ""
    username = ""
    password = ""
    organizational_unit = ""
    connection_type = ""
    hostname = ""


def read_config():
    config = ConfigManager.read_config()

    model = Model()
    model.username = config["username"]
    model.domain = config["domain"]
    model.connection_type = config["connection_type"]
    model.organizational_unit = config["organizational_unit"]
    model.hostname = os.uname()[1]

    return model


def save_config(model):
    config = vars(model).copy()

    config.pop("password", None)
    config.pop("hostname", None)
    config.pop("computer_name", None)

    ConfigManager.save_config(config)


def authenticate_user_in_ad(domain, username, password, starttls=True, ca_cert=None):
    """Check the credentials on the LDAP server.

    Returns the connection and whether the server refused the credentials.
    Both are empty if the server could not be asked, for example when it is
    not reachable or can not encrypt the connection.
    """
    ldap_user = f"{username}@{domain}"

    try:
        if not username or not password:
            #print(_("no username or password"))
            logger.error(_("no username or password"))
            return None, True

        # With StartTLS the certificate of the server is verified and the
        # password is not sent if that fails
        ldap_conn = domain_joiner_ldap.LDAP(
            domain, ldap_user, password, starttls=starttls, ca_cert=ca_cert
        )
        ldap_conn.authenticate()

    except ldap.INVALID_CREDENTIALS:
        #print(_("Invalid credentials."))
        logger.warning(_("Invalid credentials."))
        return None, True
    except ldap.SERVER_DOWN:
        #print(_("Server is not reachable."))
        logger.error(_("Server is not reachable."))
        return None, False
    except (ldap.CONNECT_ERROR, ldap.PROTOCOL_ERROR, ldap.UNAVAILABLE) as err:
        if starttls and isinstance(err, ldap.CONNECT_ERROR):
            # The certificate of the server is not trusted or has another name
            logger.error(
                _(
                    "Encrypted connection could not be established. "
                    "Give the CA certificate of the server with --ca-cert."
                )
            )
        elif starttls:
            # Active Directory answers with UNAVAILABLE if it has no certificate
            logger.error(
                _(
                    "The server could not start an encrypted connection, "
                    "it may have no certificate. --no-starttls connects without "
                    "encryption, the password is then sent unencrypted."
                )
            )
        logger.error(_("LDAP Error: %s"), err)
        return None, False
    except ldap.LDAPError as err:
        #print(_("LDAP Error:"), err)
        logger.exception(_("LDAP Error: %s"), err)
        return None, False
    except Exception as e:
        #print(_("LDAP Authenticate Exception:"), e)
        logger.exception(_("LDAP Authenticate Exception: %s"), e)
        return None, False
    else:
        # The connection is authenticated, the password is not needed anymore
        ldap_conn.password = None
        return ldap_conn, False


def check_hostname_in_ad(ldap_conn, hostname):
    try:
        #print(_("Checking if hostname {} exists in AD...").format(hostname))
        logger.info(_("Checking if hostname %s exists in AD..."), hostname)
        exists = ldap_conn.check_computer_exists_in_ad(hostname)
        #print("Hostname exists in AD:", exists)
        logger.info(_("Hostname exists in AD: %s"), exists)

        if exists:
            #print(_("Your computer still exists in Active Directory."))
            logger.warning(_("Your computer still exists in Active Directory."))
    except ldap.LDAPError as err:
        #print(_("Other LDAPError:"), err)
        logger.exception(_("Other LDAPError: %s"), err)
        sys.exit(1)
    except Exception as e:
        #print(_("LDAP Authenticate Exception:"), e)
        logger.exception(_("LDAP Authenticate Exception: %s"), e)
        sys.exit(1)
    finally:
        try:
            ldap_conn._unbind_connection()
        except Exception:
            pass


def on_interrupt(signum, frame):
    # The computer account is already created. The remaining steps are short,
    # stopping now would leave a membership that is only half configured.
    if domain_operations.join_committed:
        return

    # Stops the running command and lets join() undo its changes
    raise KeyboardInterrupt


def join_domain(
    hostname, domain, user, password, ouaddress, connection_type, workgroup
):
    is_winbind = True if connection_type == "winbind" else False
    if is_winbind and workgroup is None:
        workgroup = domain_operations.get_netbios_name(domain)
        #print("Workgroup: ", workgroup)
        logger.info("Workgroup: %s", workgroup)

    if hostname is None:
        hostname = os.uname()[1]

    old_sigint = signal.signal(signal.SIGINT, on_interrupt)
    old_sigterm = signal.signal(signal.SIGTERM, on_interrupt)

    try:
        result = domain_operations.join(
            hostname,
            domain,
            user,
            password,
            ouaddress=ouaddress,
            realmd=connection_type == "sssd",
            winbind=connection_type == "winbind",
            workgroup=workgroup,
        )
    except KeyboardInterrupt:
        # The library has undone its changes
        logger.error(_("Joining is cancelled."))
        sys.exit(130)
    finally:
        signal.signal(signal.SIGINT, old_sigint)
        signal.signal(signal.SIGTERM, old_sigterm)

    if result:
        for category, pattern in error_patterns.items():
            for key, message in pattern.items():
                if key in result:
                    #print(message)
                    logger.error(message)

        # The library has logged the error and restored the system
        sys.exit(1)

    ouaddress = ouaddress or ""

    model = Model()
    model.domain = domain
    model.username = user
    model.hostname = os.uname()[1]
    model.connection_type = connection_type
    model.organizational_unit = ouaddress
    save_config(model)


def leave_domain(username, password, domain, connection_type, starttls, ca_cert):
    # The domain and the connection type are the ones that the system
    # reports. The config file is not used for this, it can be old.
    hostname = os.uname()[1]

    is_winbind = connection_type == "winbind"

    ldap_conn, refused = authenticate_user_in_ad(
        domain, username, password, starttls, ca_cert
    )
    if refused:
        #print(_("Authentication failed. Cannot leave the domain"))
        logger.error(_("Authentication failed. Cannot leave the domain"))
        sys.exit(1)

    if ldap_conn is None:
        # Only a refusal of the server stops the leave. The leave command
        # authenticates with Kerberos itself and does not need this connection.
        logger.warning(
            _(
                "The credentials could not be checked on the LDAP server. "
                "Leaving continues, the computer account may remain in "
                "Active Directory if they are wrong."
            )
        )

    error = domain_operations.leave(
        user=username,
        password=password,
        winbind=is_winbind,
        realmd=(not is_winbind),
    )

    if error:
        try:
            if ldap_conn:
                ldap_conn._unbind_connection()
        except Exception:
            pass

        # The library has logged the error
        logger.error(_("Leaving the domain failed."))
        sys.exit(1)

    if ldap_conn:
        # The same connection is used, the password is not sent again
        check_hostname_in_ad(ldap_conn, hostname)
    else:
        logger.warning(
            _("Could not check if the computer still exists in Active Directory.")
        )
    #print(_("Successfully left the domain. Please restart your computer."))
    logger.info(_("Successfully left the domain. Please restart your computer."))


def status():
    joined_domain_name = domain_operations.list(realmd=True)
    if joined_domain_name:
        #print(_("joined={}").format(joined_domain_name))
        logger.info(_("joined=%s"), joined_domain_name)
        sys.exit(0)

    joined_domain_name = domain_operations.list(winbind=True)
    if joined_domain_name:
        #print(_("joined={}").format(joined_domain_name))
        logger.info(_("joined=%s"), joined_domain_name)
        sys.exit(0)


def change_hostname(hostname):
    # The library logs why the hostname is rejected
    if not domain_operations.config_manager.set_hostname(hostname):
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description=_("CLI application for Pardus Domain Joiner. You must run it with sudo."),
        add_help=False
    )

    parser.add_argument(
        "-h", "--help",
        action="help",
        help=_("show this help message and exit")
    )

    subparser = parser.add_subparsers(dest="command", required=True)

    # version
    subparser.add_parser("version", help=_("Show version"))

    # join
    join_parser = subparser.add_parser("join", help=_("Join a machine to the domain"))
    join_parser.add_argument("service", choices=["sssd", "winbind"])
    join_parser.add_argument("domain", help=_("Domain name"))
    join_parser.add_argument("user", help=_("Username"))
    join_parser.add_argument("-p", "--password", help=_("User password"))
    join_parser.add_argument("--ou", help=_("Organizational unit"))
    join_parser.add_argument("--workgroup")
    join_parser.add_argument("--hostname")

    # leave
    leave_parser = subparser.add_parser("leave", help=_("Leave the domain"))
    leave_parser.add_argument("user", help=_("Username"))
    leave_parser.add_argument("-p", "--password", help=_("User password"))
    leave_parser.add_argument(
        "--ca-cert",
        metavar="FILE",
        help=_("CA certificate of the server, the system certificates are used if not given"),
    )
    leave_parser.add_argument(
        "--no-starttls",
        action="store_true",
        help=_("Do not encrypt the LDAP connection, the password is sent unencrypted"),
    )

    # status
    subparser.add_parser("status", help=_("Check domain status"))

    # info
    info_parser = subparser.add_parser("info", help=_("Show discovered domain name"))
    info_parser.add_argument("domain", help=_("Domain name"))

    # change
    change_parser = subparser.add_parser("change", help=_("Change the hostname"))
    change_parser.add_argument("hostname", help=_("Hostname"))

    args = parser.parse_args()
    model = read_config()

    if hasattr(args, "password"):
        if args.password:
            # The arguments of a process can be seen by every user
            logger.warning(
                _("A password given with -p is visible to other users, prefer the prompt.")
            )
        else:
            args.password = getpass.getpass(_("Password for {}: ").format(args.user))

    if args.command == "join":
        status()
        join_domain(
            hostname=getattr(args, "hostname", None),
            domain=args.domain,
            user=args.user,
            password=args.password,
            ouaddress=getattr(args, "ou", None),
            connection_type=args.service,
            workgroup=getattr(args, "workgroup", None),
        )
    elif args.command == "leave":
        connection_type = "sssd"
        joined_domain_name = domain_operations.list(realmd=True)
        if not joined_domain_name:
            connection_type = "winbind"
            joined_domain_name = domain_operations.list(winbind=True)
        if not joined_domain_name:
            #print(_("This machine has not joined the domain before."))
            logger.warning(_("This machine has not joined the domain before."))
            sys.exit(1)
        leave_domain(
            username=args.user,
            password=args.password,
            domain=joined_domain_name.strip(),
            connection_type=connection_type,
            starttls=not args.no_starttls,
            ca_cert=args.ca_cert,
        )
    elif args.command == "status":
        status()
    elif args.command == "info":
        discover_domain = domain_operations.discover_domain(args.domain)
        if discover_domain:
            #print(_("Domain discovered:\n"), discover_domain)
            logger.info(_("Domain discovered: %s"), discover_domain)
        else:
            #print(_("Server not found: {}").format(args.domain))
            logger.error(_("Server not found: %s"), args.domain)
    elif args.command == "version":
        current_dir = os.path.dirname(os.path.abspath(__file__))
        file_path = os.path.join(current_dir, "__version__")
        default_version = "1.0.8"

        if os.path.exists(file_path):
            with open(file_path, "r") as f:
                version = f.readline().strip()
            #print(_("Version: {}").format(version))
            logger.info(_("Version: %s"), version)
        else:
            #print(_("Version: {}").format(default_version))
            logger.info(_("Version: %s"), default_version)
    elif args.command == "change":
        change_hostname(hostname=args.hostname)


if __name__ == "__main__":
    main()
