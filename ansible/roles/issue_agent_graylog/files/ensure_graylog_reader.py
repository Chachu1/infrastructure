#!/usr/bin/env python3
"""Idempotently provision a read-only Graylog user for the issue agent.

Runs on the Graylog LXC (localhost API). Admin credentials are read locally
from root-only /opt/graylog/.secrets; the read-only user's password comes from
GRAYLOG_READ_PASSWORD. No secret is ever printed.

Actions (all via Graylog 6.1 REST API with admin Basic auth):
  - ensure the reader user exists (created as a regular local user)
  - ensure it has only the built-in Reader role and no extra permissions
  - ensure the account is enabled
  - ensure the configured password works (rotate only when auth fails)
  - verify it can read/search messages and is denied user-management APIs

Prints only `changed=true|false ...` sanitized status on success.
"""

import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


class ProvisionError(RuntimeError):
    pass


def read_admin_password(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if line.startswith("ROOT="):
                    value = line.split("=", 1)[1].strip()
                    if value:
                        return value
    except OSError as exc:
        raise ProvisionError(f"cannot read Graylog secrets file: {exc}") from exc
    raise ProvisionError("ROOT= entry not found in Graylog secrets file")


def basic_auth(username, password):
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


class Api:
    def __init__(self, base_url, secrets):
        self.base_url = base_url.rstrip("/")
        self.secrets = [secret for secret in secrets if secret]

    def _redact(self, text):
        out = text
        for secret in self.secrets:
            out = out.replace(secret, "***")
        return out

    def request(self, method, path, auth, body=None):
        url = self.base_url + path
        data = None
        headers = {
            "Accept": "application/json",
            "X-Requested-By": "issue-agent-provisioner",
        }
        if auth:
            headers["Authorization"] = auth
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        except urllib.error.URLError as exc:
            raise ProvisionError(f"Graylog API unreachable: {self._redact(str(exc))}") from exc
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                parsed = self._redact(raw.decode("utf-8", errors="replace"))
        return status, parsed

    def detail(self, response):
        if isinstance(response, dict):
            msg = response.get("message") or response.get("type") or response
            return self._redact(str(msg))[:300]
        return self._redact(str(response))[:300]


def fail_expected(action, status, response):
    if isinstance(response, dict):
        msg = response.get("message") or response.get("type") or ""
        detail = f" ({msg})" if msg else ""
    else:
        detail = ""
    raise ProvisionError(f"{action} failed: HTTP {status}{detail}")


def main():
    base_url = os.environ.get("GRAYLOG_URL", "http://127.0.0.1:9000")
    secrets_file = os.environ.get("GRAYLOG_ADMIN_SECRETS_FILE", "/opt/graylog/.secrets")
    admin_user = os.environ.get("GRAYLOG_ADMIN_USER", "admin")
    read_user = os.environ.get("GRAYLOG_READ_USER", "issue-agent-reader").strip()
    read_password = os.environ.get("GRAYLOG_READ_PASSWORD", "")
    read_role = os.environ.get("GRAYLOG_READ_ROLE", "Reader").strip()

    if not read_user:
        raise ProvisionError("GRAYLOG_READ_USER must not be empty")
    if len(read_password) < 16:
        raise ProvisionError("GRAYLOG_READ_PASSWORD must be at least 16 characters")

    admin_password = read_admin_password(secrets_file)
    api = Api(base_url, [admin_password, read_password])
    admin_auth = basic_auth(admin_user, admin_password)
    read_auth = basic_auth(read_user, read_password)
    changed = False

    # Resolve the role and its permission set for validation.
    status, roles_payload = api.request("GET", "/api/roles", admin_auth)
    if status != 200 or not isinstance(roles_payload, dict):
        fail_expected("list roles", status, roles_payload)
    role_def = None
    for role in roles_payload.get("roles", []):
        if role.get("name") == read_role:
            role_def = role
            break
    if role_def is None:
        raise ProvisionError(f"Graylog role '{read_role}' not found")
    role_permissions = set(role_def.get("permissions") or [])
    if "*" in role_permissions or not role_permissions:
        raise ProvisionError(f"role '{read_role}' is not a read-only role")

    user_path = "/api/users/" + urllib.parse.quote(read_user, safe="")
    status, user = api.request("GET", user_path, admin_auth)

    if status == 404:
        create_body = {
            "username": read_user,
            "first_name": "Issue Agent",
            "last_name": "Read-Only Reader",
            "email": f"{read_user}@graylog.local",
            "password": read_password,
            "permissions": [],
            "roles": [read_role],
            "timezone": "UTC",
            "session_timeout_ms": 3600000,
            "service_account": False,
        }
        status, response = api.request("POST", "/api/users", admin_auth, create_body)
        if status not in (200, 201):
            fail_expected("create reader user", status, response)
        changed = True
        status, user = api.request("GET", user_path, admin_auth)
        if status != 200 or not isinstance(user, dict):
            fail_expected("reload created reader user", status, user)
    elif status != 200 or not isinstance(user, dict):
        fail_expected("load reader user", status, user)

    user_id = user.get("id")
    if not user_id:
        raise ProvisionError("reader user response did not include an id")

    # Ensure only the read-only role, no explicit extra permissions and not a
    # service account (normal local user with Basic auth).
    current_roles = sorted(user.get("roles") or [])
    effective_permissions = set(user.get("permissions") or [])
    extra_permissions = effective_permissions - role_permissions
    needs_update = (
        current_roles != [read_role]
        or bool(extra_permissions)
        or bool(user.get("grn_permissions"))
        or bool(user.get("service_account"))
    )
    if needs_update:
        update_body = {
            "first_name": user.get("first_name") or "Issue Agent",
            "last_name": user.get("last_name") or "Read-Only Reader",
            "email": user.get("email") or f"{read_user}@graylog.local",
            "permissions": [],
            "roles": [read_role],
            "timezone": "UTC",
            "session_timeout_ms": 3600000,
            "service_account": False,
        }
        status, response = api.request(
            "PUT", "/api/users/" + urllib.parse.quote(user_id, safe=""), admin_auth, update_body
        )
        if status not in (200, 204):
            fail_expected("update reader user roles/permissions", status, response)
        changed = True
        status, user = api.request("GET", user_path, admin_auth)
        if status != 200 or not isinstance(user, dict):
            fail_expected("reload updated reader user", status, user)

    # Ensure account is enabled.
    if user.get("account_status") != "enabled":
        status, response = api.request(
            "PUT",
            "/api/users/" + urllib.parse.quote(user_id, safe="") + "/status/enabled",
            admin_auth,
        )
        if status not in (200, 204, 304):
            fail_expected("enable reader user", status, response)
        changed = True

    # Verify the password by authenticating as the read-only user; rotate via
    # admin only when authentication is rejected. (Admin wildcard skips old pw.)
    status, response = api.request("GET", "/api/system", read_auth)
    if status in (401, 403):
        status, response = api.request(
            "PUT",
            "/api/users/" + urllib.parse.quote(user_id, safe="") + "/password",
            admin_auth,
            {"old_password": "", "password": read_password},
        )
        if status not in (200, 204):
            fail_expected("set reader user password", status, response)
        changed = True
        status, response = api.request("GET", "/api/system", read_auth)
    if status != 200:
        fail_expected("verify reader authentication", status, response)

    # Verify final role assignment and effective permissions.
    status, final_user = api.request("GET", user_path, admin_auth)
    if status != 200 or not isinstance(final_user, dict):
        fail_expected("verify final reader user", status, final_user)
    if sorted(final_user.get("roles") or []) != [read_role]:
        raise ProvisionError("reader user roles do not match the requested read-only role")
    final_extra = set(final_user.get("permissions") or []) - role_permissions
    if final_extra:
        raise ProvisionError("reader user has unexpected permissions: " + ", ".join(sorted(final_extra)))

    # Verify message read/search works with the read-only credential.
    status, search_payload = api.request(
        "GET",
        "/api/search/universal/relative?query=*&range=300&limit=1",
        read_auth,
    )
    if status != 200:
        fail_expected("verify reader message search", status, search_payload)

    # Verify configuration/user-management API is denied (not an admin).
    status, denied = api.request("GET", "/api/users", read_auth)
    if status != 403:
        fail_expected("verify reader denied user-management API (expected 403)", status, denied)

    print(
        "changed="
        + ("true" if changed else "false")
        + f" user={read_user} role={read_role} search_status=200 user_admin_status=403"
    )


if __name__ == "__main__":
    try:
        main()
    except ProvisionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
