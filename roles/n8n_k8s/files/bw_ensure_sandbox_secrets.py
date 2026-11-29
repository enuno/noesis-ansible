#!/usr/bin/env python3
"""Ensure the n8n Sandbox Service credentials exist in Bitwarden SM.

Secret names arrive as JSON on stdin. Secret values are generated and sent
through the Bitwarden SDK request body; neither values nor SDK exception text
are printed or passed in argv. Existing in-project values are reused and never
rotated implicitly.
"""
from __future__ import annotations

import collections
import json
import os
import re
import secrets
import sys
from typing import Any
from uuid import UUID

from bitwarden_sdk import BitwardenClient, DeviceType, client_settings_from_dict


class SecretEnsureError(RuntimeError):
    """A sanitized, value-free refusal or SDK failure."""


def main() -> int:
    stage = "input"
    try:
        keys = json.load(sys.stdin)
        project_id = os.environ["N8N_SANDBOX_BW_PROJECT_ID"]
        token = os.environ.get("BWS_ACCESS_TOKEN", "")
        api_url = os.environ.get("N8N_SANDBOX_BW_API_URL", "https://api.bitwarden.com")
        identity_url = os.environ.get(
            "N8N_SANDBOX_BW_IDENTITY_URL", "https://identity.bitwarden.com"
        )
        dry_run = os.environ.get("N8N_SANDBOX_BW_DRY_RUN", "false").lower() == "true"
        if not token:
            raise SecretEnsureError("BWS_ACCESS_TOKEN is absent from the controller environment")
        UUID(project_id)
        if not isinstance(keys, list) or not keys:
            raise SecretEnsureError("no Bitwarden secret names were supplied")
        if any(not isinstance(key, str) or not re.fullmatch(
            r"N8N_K3S_DEFAULT_SANDBOX_[A-Z0-9_]+", key
        ) for key in keys):
            raise SecretEnsureError("a supplied record name is outside the n8n sandbox prefix")
        duplicates = sorted(key for key, count in collections.Counter(keys).items() if count > 1)
        if duplicates:
            raise SecretEnsureError("duplicate requested record names")

        client = BitwardenClient(
            client_settings_from_dict(
                {
                    "apiUrl": api_url,
                    "identityUrl": identity_url,
                    "deviceType": DeviceType.SDK,
                    "userAgent": "noesis-praxis-ansible",
                }
            )
        )
        client.auth().login_access_token(token)
        stage = "project-read"
        project = client.projects().get(project_id).data
        if str(project.id) != project_id:
            raise SecretEnsureError("Bitwarden returned a different project id")
        organization_id = str(project.organization_id)

        stage = "record-list"
        records = client.secrets().list(organization_id).data.data
        in_project = [
            record for record in records
            if project_id in {str(item) for item in (record.project_ids or [])}
        ]
        by_key: dict[str, list[Any]] = collections.defaultdict(list)
        for record in in_project:
            by_key[record.key].append(record)

        existing: set[str] = set()
        stage = "preflight-existing-records"
        for key in keys:
            matches = by_key.get(key, [])
            if len(matches) > 1:
                raise SecretEnsureError("duplicate record names exist in the target project")
            if not matches:
                continue
            record = client.secrets().get(str(matches[0].id)).data
            if record.key != key or str(record.project_id) != project_id or not record.value:
                raise SecretEnsureError("existing record failed key, project, or value verification")
            existing.add(key)

        missing = [key for key in keys if key not in existing]
        if dry_run:
            print(json.dumps({
                "created_count": len(missing),
                "reused_count": len(existing),
                "dry_run": True,
            }, sort_keys=True))
            return 0

        created = 0
        stage = "create-missing-records"
        for key in missing:
            value = secrets.token_urlsafe(32)
            try:
                record = client.secrets().create(
                    organization_id,
                    key,
                    value,
                    None,
                    [UUID(project_id)],
                ).data
            except Exception as exc:  # noqa: BLE001 - SDK errors may echo payloads
                raise SecretEnsureError(
                    f"Bitwarden SDK create failed for {key} ({type(exc).__name__})"
                ) from exc
            if record.key != key or str(record.project_id) != project_id:
                raise SecretEnsureError("create response did not match requested key/project")
            stored = client.secrets().get(str(record.id)).data
            if stored.key != key or str(stored.project_id) != project_id or stored.value != value:
                raise SecretEnsureError("created record read-back verification failed")
            created += 1

        print(json.dumps({
            "created_count": created,
            "reused_count": len(existing),
            "dry_run": False,
        }, sort_keys=True))
        return 0
    except SecretEnsureError as exc:
        print(f"Bitwarden ensure refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - never print SDK exception text
        print(f"Bitwarden ensure failed at {stage} ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
