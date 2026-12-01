#!/usr/bin/env python3
"""Bitwarden Secrets Manager helper for roles/argocd.

Runs on the Ansible CONTROL NODE only (delegate_to: localhost, no_log).
Follows the scripts/hermes_bws_resolve.py convention: the access token comes
from BWS_ACCESS_TOKEN in the environment and every request parameter,
including any secret value to write, travels on STDIN as JSON. Nothing secret
is ever placed on argv, where `ps` would show it (the `bws secret create`
CLI takes the value as a positional argument, so it is NOT used here).

Operations (request JSON on stdin):

  {"op": "resolve", "project_id": "<uuid>", "organization_id": "<uuid|''>",
   "keys": {"<logical>": "<BWS_KEY>", ...},
   "fetch": ["<logical>", ...],       # values returned only for these
   "probe": ["<logical>", ...],       # value read and checked non-empty,
                                      # then discarded (access pre-flight)
   "require": ["<logical>", ...]}     # absence of these is an error
  -> {"organization_id": "<uuid>",
      "present": {"<logical>": true|false, ...},
      "values": {"<logical>": "<value>", ...}}

  {"op": "upsert", "project_id": "<uuid>", "organization_id": "<uuid|''>",
   "note": "<text>", "items": {"<BWS_KEY>": "<value>", ...}}
  -> {"results": {"<BWS_KEY>": {"action": "created|updated|unchanged",
                               "id": "<uuid>"}},
      "changed": true|false}

Identity is the secret KEY within the project. A key matching more than one
record in the project fails closed: the helper never picks one arbitrarily.
Absence is only reported after a successful list, so a permission or network
failure can never be mistaken for "secret does not exist".

Output never contains a secret value except in resolve.values for the
logical names the caller explicitly asked to fetch. Errors print a fixed,
value-free message to stderr and exit non-zero.
"""
import json
import os
import sys
from uuid import UUID


class HelperError(Exception):
    """An error whose message is safe to print (contains no secret value)."""


def _data(response, what):
    """Unwrap an SDK ResponseFor* object, failing closed on success=False."""
    if response is None or not getattr(response, "success", False):
        raise HelperError(f"Bitwarden request failed: {what}")
    data = getattr(response, "data", None)
    if data is None:
        raise HelperError(f"Bitwarden returned no data: {what}")
    return data


def _project_org(client, project_id, organization_id):
    project = _data(client.projects().get(str(project_id)), "project get")
    org = UUID(str(project.organization_id))
    if organization_id and org != organization_id:
        raise HelperError("project does not belong to the configured organization")
    return org


def _index(client, org, project_id, wanted_keys):
    """Map each wanted key to the list of record ids in the project."""
    listed = _data(client.secrets().list(str(org)), "secret list").data or []
    index = {key: [] for key in wanted_keys}
    for entry in listed:
        if entry.key not in index:
            continue
        projects = [UUID(str(p)) for p in (entry.project_ids or [])]
        if project_id in projects:
            index[entry.key].append(str(entry.id))
    ambiguous = sorted(k for k, ids in index.items() if len(ids) > 1)
    if ambiguous:
        raise HelperError("ambiguous Bitwarden keys (more than one record): "
                          + ", ".join(ambiguous))
    return index


def _get(client, record_id, key, project_id):
    item = _data(client.secrets().get(record_id), f"secret get {key}")
    if item.key != key:
        raise HelperError(f"record for {key} returned a different key")
    if item.project_id is not None and UUID(str(item.project_id)) != project_id:
        raise HelperError(f"record for {key} is not in the expected project")
    return item


def resolve(client, request):
    project_id = UUID(request["project_id"])
    organization_id = UUID(request["organization_id"]) if request.get("organization_id") else None
    keys = request.get("keys") or {}
    fetch = request.get("fetch") or []
    probe = request.get("probe") or []
    require = request.get("require") or []
    unknown = sorted(set(fetch + probe + require) - set(keys))
    if unknown:
        raise HelperError("unknown logical names: " + ", ".join(unknown))

    org = _project_org(client, project_id, organization_id)
    index = _index(client, org, project_id, set(keys.values()))
    present = {logical: len(index[key]) == 1 for logical, key in keys.items()}
    missing = sorted(logical for logical in require if not present[logical])
    if missing:
        raise HelperError("required Bitwarden keys missing: "
                          + ", ".join(keys[m] for m in missing))

    for logical in probe:
        if not present[logical]:
            raise HelperError(f"probe key missing: {keys[logical]}")
        item = _get(client, index[keys[logical]][0], keys[logical], project_id)
        if not item.value:
            raise HelperError(f"empty Bitwarden value for {keys[logical]}")
        del item  # value discarded: the probe proves read access only

    values = {}
    for logical in fetch:
        if not present[logical]:
            continue
        item = _get(client, index[keys[logical]][0], keys[logical], project_id)
        if not item.value:
            raise HelperError(f"empty Bitwarden value for {keys[logical]}")
        values[logical] = item.value
    return {"organization_id": str(org), "present": present, "values": values}


def upsert(client, request):
    project_id = UUID(request["project_id"])
    organization_id = UUID(request["organization_id"]) if request.get("organization_id") else None
    items = request.get("items") or {}
    note = request.get("note") or ""
    if not items:
        raise HelperError("upsert called with no items")
    if any(not isinstance(v, str) or not v for v in items.values()):
        raise HelperError("upsert values must be non-empty strings")

    org = _project_org(client, project_id, organization_id)
    index = _index(client, org, project_id, set(items))
    results = {}
    for key, value in items.items():
        ids = index[key]
        if ids:
            item = _get(client, ids[0], key, project_id)
            if item.value == value:
                results[key] = {"action": "unchanged", "id": str(item.id)}
                continue
            updated = _data(client.secrets().update(str(org), str(item.id), key, value,
                                                    item.note, [project_id]),
                            f"secret update {key}")
            record_id, action = str(updated.id), "updated"
        else:
            created = _data(client.secrets().create(org, key, value, note, [project_id]),
                            f"secret create {key}")
            record_id, action = str(created.id), "created"
        verified = _get(client, record_id, key, project_id)
        if verified.value != value:
            raise HelperError(f"read-back mismatch for {key}")
        results[key] = {"action": action, "id": record_id}
    changed = any(r["action"] != "unchanged" for r in results.values())
    return {"results": results, "changed": changed}


OPERATIONS = {"resolve": resolve, "upsert": upsert}


def make_client():
    from bitwarden_sdk import BitwardenClient  # controller-only dependency

    token = os.environ.get("BWS_ACCESS_TOKEN", "").strip()
    if not token:
        raise HelperError("BWS_ACCESS_TOKEN is not set in the controller environment")
    client = BitwardenClient()
    client.auth().login_access_token(token)
    return client


def main(argv=None, stdin=None, client_factory=make_client):
    stdin = stdin if stdin is not None else sys.stdin
    try:
        request = json.load(stdin)
        operation = OPERATIONS.get(request.get("op"))
        if operation is None:
            raise HelperError("unknown op")
        result = operation(client_factory(), request)
    except HelperError as exc:
        print(f"argocd_bws: {exc}", file=sys.stderr)
        return 2
    except Exception:  # noqa: BLE001 - SDK errors may embed URLs/tokens; never echo them
        print("argocd_bws: Bitwarden operation failed; check access token, project id, "
              "duplicates, or bitwarden-sdk availability", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
