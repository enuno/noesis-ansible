#!/usr/bin/env python3
"""MOCK of roles/argocd/files/argocd_bws.py for the offline suite.

This stub never talks to Bitwarden. It answers the helper's stdin protocol
from a fixture file (FAKE_BWS_FIXTURE, JSON {"BWS_KEY": "value", ...}) and
records what it was called with into FAKE_BWS_LOG (argv and the request's
item KEYS, never values) so the suite can prove:
  * secret values reach the helper on stdin, never on argv;
  * the role asks for the keys it should.

A passing suite against this mock proves the Ansible wiring only. It does NOT
prove interoperability with the real Bitwarden Secrets Manager API.
"""
import json
import os
import sys


def main():
    request = json.load(sys.stdin)
    with open(os.environ["FAKE_BWS_FIXTURE"]) as fh:
        store = json.load(fh)
    log_path = os.environ.get("FAKE_BWS_LOG")
    if os.environ.get("FAKE_BWS_FAIL") == "1":
        print("argocd_bws: simulated access failure", file=sys.stderr)
        return 2
    entry = {"argv": sys.argv, "op": request.get("op")}
    if request.get("op") == "resolve":
        keys = request.get("keys", {})
        present = {logical: key in store for logical, key in keys.items()}
        missing = [keys[r] for r in request.get("require", []) if not present.get(r)]
        missing += [keys[p] for p in request.get("probe", []) if not present.get(p)]
        entry.update({"keys": sorted(keys.values()), "fetch": request.get("fetch", [])})
        if missing:
            result, rc = None, 2
            print("argocd_bws: required Bitwarden keys missing: " + ", ".join(sorted(set(missing))),
                  file=sys.stderr)
        else:
            values = {logical: store[keys[logical]]
                      for logical in request.get("fetch", []) if present.get(logical)}
            result, rc = {"organization_id": "00000000-0000-0000-0000-000000000000",
                          "present": present, "values": values}, 0
    elif request.get("op") == "upsert":
        items = request.get("items", {})
        entry.update({"item_keys": sorted(items)})
        results = {}
        for key, value in items.items():
            action = "unchanged" if store.get(key) == value else ("updated" if key in store else "created")
            store[key] = value
            results[key] = {"action": action, "id": "11111111-1111-1111-1111-111111111111"}
        with open(os.environ["FAKE_BWS_FIXTURE"], "w") as fh:
            json.dump(store, fh)
        result, rc = {"results": results,
                      "changed": any(r["action"] != "unchanged" for r in results.values())}, 0
    else:
        result, rc = None, 2
        print("argocd_bws: unknown op", file=sys.stderr)
    if log_path:
        with open(log_path, "a") as fh:
            fh.write(json.dumps(entry) + "\n")
    if result is not None:
        print(json.dumps(result))
    return rc


if __name__ == "__main__":
    sys.exit(main())
