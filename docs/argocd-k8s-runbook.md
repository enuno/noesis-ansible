# Argo CD on Kubernetes: tailnet-only, Bitwarden-backed

Role `roles/argocd`, playbook `playbooks/argocd-k8s.yml`, inventory
`inventory/argocd-k8s/`, offline suite `tests/argocd/test_offline.py`.

Status: written, linted and tested offline only. It has not been deployed to
any cluster, tailnet or Bitwarden project. Deployment, activation and a canary
each need separate explicit approval.

## 1. What it does

- Installs Argo CD from the official `argo/argo-cd` Helm chart, pinned, using
  `kubernetes.core.helm` on the control node against an explicit kubeconfig
  and context.
- Keeps `argocd-server` a ClusterIP Service. It exposes the Service only through a
  Tailscale L7 Ingress (`ingressClassName: tailscale`, `tls.hosts: [argocd]`),
  so the operator provisions `https://argocd.<tailnet>.ts.net` with a
  Let's Encrypt certificate issued through Tailscale.
- Reads every secret from Bitwarden Secrets Manager (BWS). With an extra
  opt-in, it escrows the admin password that Argo CD generates on first start.
- Is a no-op unless `argocd_enabled=true`.

## 2. Pinned versions and sources (checked 2026-11-27)

| Artifact | Pin | Source |
| --- | --- | --- |
| argo-cd Helm chart | `10.20.0` (digest `sha256:1b0a923d9deba35e…`, created 2026-11-25) | https://argoproj.github.io/argo-helm/index.yaml |
| Argo CD | `v3.6.3` (chart appVersion; GitHub release, not prerelease, 2026-11-24) | https://github.com/argoproj/argo-cd/releases/tag/v3.6.3 |
| tailscale-operator chart (optional install) | `1.104.7` (digest `sha256:55d1df3c16b2ac18…`, created 2026-11-12) | https://pkgs.tailscale.com/helmcharts/index.yaml |
| kubernetes.core | `>=6.6.0,<7.0.0` (6.6.0 = current Galaxy) | `requirements/argocd.yml` |
| Python: kubernetes / PyYAML / bitwarden-sdk | `>=33.1.0,<38` / `>=6.0.1,<7` / `==2.1.0` | `requirements/argocd-controller.txt` |
| bws CLI (installed, not used for writes) | 2.1.0 | `/usr/local/bin/bws --version` |

The repo's vendored operator chart (`charts/vendor/tailscale-operator`) is
1.104.1, which is the version `roles/tailscale_k8s` installs. Its templates
are byte-identical to 1.104.7; only `Chart.yaml` differs. This role never
upgrades an existing operator.

## 3. Prerequisites (manual; the play changes none of these)

### 3.1 Controller

```bash
ansible-galaxy collection install -r requirements/argocd.yml
"$(ansible-playbook --version | sed -n 's/.*python version.*(\(.*\))$/\1/p')" -m pip install -r requirements/argocd-controller.txt
```

The inventory sets `ansible_python_interpreter: "{{ ansible_playbook_python }}"`.
That interpreter needs `kubernetes`, `PyYAML` and `bitwarden-sdk`. If
bitwarden-sdk lives in another venv, set `argocd_bws_python` to that venv's
interpreter, as `roles/hermes_agent_helm` does.

Set `argocd_kubeconfig` and `argocd_context` in an operator-controlled
inventory or with `-e`. They are empty on purpose. The kubeconfig must be
readable by the user that runs `ansible-playbook`. Never commit kubeconfig
contents.

### 3.2 Tailscale (tailnet policy changes for you to make)

The operator must already be installed and ready. Preflight checks the CRDs
`connectors`, `proxyclasses` and `proxygroups.tailscale.com`, the operator
Deployment, and the `tailscale` IngressClass. This repo installs the operator
with `roles/tailscale_k8s` (fullname `tailscale-operator`, operator tag
`tag:k3s`).

Required in the tailnet policy file. Sources:
https://tailscale.com/docs/kubernetes-operator/install-operator and
https://tailscale.com/docs/kubernetes-operator/reference/tags.

1. `tagOwners` must let the operator's tag own every tag in
   `argocd_tailscale_tags`. For the default `tag:k8s` with this repo's
   operator tag:

   ```json
   "tagOwners": { "tag:k3s": [], "tag:k8s": ["tag:k3s"] }
   ```

   With an upstream-default operator (`tag:k8s-operator`):
   `"tag:k8s": ["tag:k8s-operator"]`. If the existing openclaw/n8n proxies
   already enroll with `tag:k8s`, this is already in place. Check it before you
   apply anything.
2. A grant or ACL that lets the intended humans reach `tag:k8s` on TCP 443,
   for example
   `{"src": ["group:admins"], "dst": ["tag:k8s"], "ip": ["tcp:443"]}`. Scope
   it to the people who should reach Argo CD. If you want Argo CD isolated
   from other `tag:k8s` proxies, use a dedicated tag (for example
   `tag:argocd`). Add it to `argocd_tailscale_tags` and
   `argocd_tailscale_allowed_tags`, and give it a tagOwner as in step 1.
3. HTTPS certificates and MagicDNS must be enabled for the tailnet. L7
   Ingress requires both
   (https://tailscale.com/docs/kubernetes-operator/reference/limitations).
4. Do not add a `funnel` nodeAttr for these tags. The play refuses the
   `tailscale.com/funnel` annotation in any case.
5. Tailnet Lock is on in this tailnet. After the first apply, the new proxy
   device (`argocd`) must be signed from a trusted signing node
   (noesis-praxis: `sudo tailscale lock sign nodekey:<key>`), or MagicDNS
   will not publish it and validation will time out on the Ingress hostname.

OAuth client, needed only for `argocd_tailscale_operator_install=true`.
Create it under Trust credentials with write scopes
`General/Services`, `Devices/Core` and `Keys/Auth Keys`, each bound to the
operator tag. Store the client ID and secret in BWS as
`TAILSCALE_K3S_OPERATOR_OAUTH_CLIENT_ID` and
`TAILSCALE_K3S_OPERATOR_OAUTH_CLIENT_SECRET`.

### 3.3 Bitwarden Secrets Manager (manual)

- Project: `72974d0e-81af-4678-bab7-b46000985859`, the repo standard
  (`inventory/gbrain-k8s`, `roles/mcpjungle`, `roles/hermes_agent_helm`).
  Organization: `93331de5-fa6e-44ab-8aee-b3840034e681`.
- Machine account: a dedicated account, for example `argocd-k8s-deployer`,
  with access to that project only. Least privilege:
  - read-only access to the project. This is enough when
    `argocd_bws_write_enabled=false`.
  - read & write access, needed only while `argocd_bws_write_enabled=true`.
    The write path creates or edits secrets; it never deletes them.

  The play never creates or changes projects, machine accounts or access
  policies.
- Access token: a machine-account access token, exported as
  `BWS_ACCESS_TOKEN` in the shell that runs `ansible-playbook`, for that run
  only. It is not an inventory variable, not on argv, and never copied to the
  cluster. Do not export it in `.bashrc`, because a non-interactive shell
  ignores it. Do not paste it into a terminal whose history is kept.
- Keys (`argocd_bws_secret_keys`, convention `SERVICE_NAME_K3S_SECRET_NAME`):

  | Key | Needed | Content |
  | --- | --- | --- |
  | `ARGOCD_K3S_BWS_PREFLIGHT` | always; create it by hand | any non-empty, non-sensitive value. The pre-flight reads it and discards the value. |
  | `ARGOCD_K3S_ADMIN_PASSWORD` | written by the escrow | admin plaintext, for humans |
  | `ARGOCD_K3S_ADMIN_PASSWORD_BCRYPT` | optional input / escrow | bcrypt hash (`$2a$…`) for `argocd-secret` `admin.password` |
  | `ARGOCD_K3S_ADMIN_PASSWORD_MTIME` | with the hash | RFC3339 time for `admin.passwordMtime` |
  | `ARGOCD_K3S_SERVER_SECRETKEY` | optional | `server.secretkey` (JWT signing). If it is absent, Argo CD generates its own. |
  | `ARGOCD_K3S_OIDC_CLIENT_SECRET` | if `argocd_oidc_enabled` | delivered into `argocd-secret` as `oidc.argocd.clientSecret` |
  | `TAILSCALE_K3S_OPERATOR_OAUTH_CLIENT_ID` / `_SECRET` | operator install only | OAuth client |
  | per-repo keys named in `argocd_repositories` | if used | Git username / token / SSH key |
  | per-key names in `argocd_notifications_secret_items` | if used | notification service tokens |

  Identity is the key name within the project. A key that matches more than
  one record fails the run. Resolve the duplicate in Bitwarden.

## 4. Secret flow and delivery options

Read path: `tasks/secrets-read.yml` runs `files/argocd_bws.py` on the
controller. The helper uses the official `bitwarden-sdk`, the same SDK as
`scripts/hermes_bws_resolve.py`. Requests go on stdin and the token comes
from the environment. It first does a full read of `ARGOCD_K3S_BWS_PREFLIGHT`
(value discarded). If that fails, the play stops before any cluster change.
The helper reports absence only after a successful list, so an auth or
network failure can never look like "secret missing".

Write path, opt-in: `tasks/secrets-writeback.yml`. On the first install,
Bitwarden holds no admin hash, so argocd-server generates
`argocd-initial-admin-secret` and writes the hash into `argocd-secret`. With
`argocd_bws_write_enabled=true`, the role reads both from the cluster and
upserts three keys: plaintext, hash and mtime. Values travel on stdin, never
argv. The `bws secret create KEY VALUE PROJECT` CLI puts the value on argv
and is not used. The helper looks each key up first, creates or updates only
when the key is absent or different, then reads it back. A second run reports
`unchanged`. Deleting `argocd-initial-admin-secret` is a separate gate,
`argocd_delete_initial_admin_secret=true`, with its own block. It runs on the
escrow run or on any later run, and it can be retried. It deletes the secret
only when Bitwarden holds all three admin keys and the escrowed plaintext
equals the initial secret's password. Otherwise it refuses.

Delivery options:

| Option | Direction | Status |
| --- | --- | --- |
| (a) Ansible reads BWS on the controller and writes Secrets with `kubernetes.core.k8s` (`no_log`, `diff: false`) | Bitwarden → Kubernetes, plus the explicit opt-in write-back above | default and only implemented option |
| (b) Bitwarden `sm-operator` (`BitwardenSecret` CR) | Bitwarden → Kubernetes only (read-only) | documented, not implemented. `argocd_secrets_delivery: sm-operator` is refused. |

Why (b) is not implemented. Sources: https://bitwarden.com/help/secrets-manager-kubernetes-operator/,
https://github.com/bitwarden/sm-kubernetes `api/v1/bitwardensecret_types.go`,
chart `sm-operator` 2.0.3 / app 2.1.0.
- It is a one-way sync controller. It has no write path, so it cannot escrow
  the generated admin password.
- Each `BitwardenSecret` creates and owns a whole Opaque Secret. The spec has
  no field for labels or for merging into an existing Secret. Argo CD needs
  the admin hash inside `argocd-secret`, which Argo CD also writes
  (`server.secretkey`). Repository Secrets need the label
  `argocd.argoproj.io/secret-type`, and `$secret:key` references need
  `app.kubernetes.io/part-of: argocd`.
- It needs a machine-account token stored as a Secret inside the cluster,
  which widens the token's exposure.

(b) could fit later for application workloads that consume plain Opaque
Secrets. Install it separately and give it a read-only machine account.

## 5. TLS mode behind the Tailscale proxy

Default: `argocd_server_backend_tls: false`. The Tailscale proxy terminates
TLS. The role sets `configs.params."server.insecure": "true"`, which renders
`argocd-cmd-params-cm`, and points the Ingress at Service port `http` (80).
Argo CD documents this mode for TLS-terminating proxies
(https://argo-cd.readthedocs.io/en/stable/operator-manual/ingress/). The
chart rolls the pods when the params change (`checksum/cmd-params`).
`configs.cm.url` is `https://argocd.<tailnet>.ts.net`.

The hop from the proxy pod (tailscale namespace) to argocd-server is
in-cluster plaintext HTTP. If that is unacceptable, set
`argocd_server_backend_tls: true`. argocd-server then keeps its self-signed
TLS, and the Ingress targets port `https` (443). The operator proxies with
`https+insecure://`, which encrypts the hop but does not verify the backend
certificate (tailscale v1.104.7 `cmd/k8s-operator/ingress.go`).

CLI: the tailnet endpoint is an HTTP reverse proxy (Tailscale Serve). Use
`argocd login argocd.<tailnet>.ts.net --grpc-web`. Native gRPC through the
proxy has not been verified.

## 6. Apply order (each step needs approval)

```bash
# 0. Offline (no cluster, no Bitwarden)
python3 tests/argocd/test_offline.py
ansible-playbook -i inventory/argocd-k8s/hosts.ini playbooks/argocd-k8s.yml --syntax-check
ansible-lint roles/argocd playbooks/argocd-k8s.yml && yamllint roles/argocd playbooks/argocd-k8s.yml inventory/argocd-k8s

# 1. Read-only preview against the approved target (reads BWS and the cluster)
export BWS_ACCESS_TOKEN=...   # from the approved mechanism, this shell only
ansible-playbook -i inventory/argocd-k8s/hosts.ini playbooks/argocd-k8s.yml \
  -e argocd_enabled=true -e argocd_kubeconfig=<path> -e argocd_context=<ctx> --check --diff

# 2. Install (operator must already be present)
ansible-playbook ... -e argocd_enabled=true -e argocd_kubeconfig=<path> -e argocd_context=<ctx>

# 3. Escrow the generated admin credential (needs a write-capable token)
ansible-playbook ... --tags argocd_secrets -e argocd_enabled=true -e argocd_bws_write_enabled=true

# 4. After verifying a login with the escrowed password, drop the initial secret
#    (read-only token is enough; works on any later run and can be retried)
ansible-playbook ... --tags argocd_secrets -e argocd_enabled=true \
  -e argocd_delete_initial_admin_secret=true

# 5. Idempotency: rerun step 2 and require changed=0
```

Under `--check`, Bitwarden reads still run, because they are read-only and
are the gate. Writes and readiness waits are skipped. Check mode does not
prove a deployment or idempotency.

Logging: all secret-handling tasks are `no_log`. Do not run with
`ANSIBLE_NO_LOG=false` overrides, `ANSIBLE_KEEP_REMOTE_FILES=1`, or
`-e ansible_no_log=false`. Module arguments, including no_log values, sit
briefly in Ansible's temp directory on the controller, and keep-remote-files
would leave them on disk. Don't paste `-vvv` output from a real run
anywhere public.

## 7. First login and verification

1. `https://argocd.<tailnet>.ts.net` from a tailnet device that the grant
   allows. Username `admin`; the password is `ARGOCD_K3S_ADMIN_PASSWORD` in
   Bitwarden.
2. The play's validation checks that every Service in the namespace is
   ClusterIP, that every Ingress uses class tailscale with no funnel, that
   the Ingress status hostname equals the FQDN, and that the proxy StatefulSet
   (labels `tailscale.com/parent-resource=argocd-server-tailscale`,
   `parent-resource-ns=argocd`, `parent-resource-type=ingress`) is Ready.
3. HTTPS probe: `GET https://argocd.<tailnet>.ts.net/healthz` with the
   certificate verified, run from the control node only if
   `tailscale status --json` reports `BackendState: Running` there.
   Otherwise the report says `NOT RUN - <reason>`.
4. Manual, by hand: from a device that is not on the tailnet, confirm the
   hostname does not resolve or connect.

## 8. Rotation

| Credential | Steps | Restarts |
| --- | --- | --- |
| Admin password | Generate a new password. Compute a bcrypt hash (`htpasswd -nbBC 10 "" '<pw>' \| tr -d ':\n' \| sed 's/$2y/$2a/'`, typed into a shell without history, or `argocd account update-password` and then read the new hash from `argocd-secret`). Update all three `ARGOCD_K3S_ADMIN_PASSWORD*` keys in Bitwarden with a new mtime, then rerun `--tags argocd_secrets`. | none. argocd-server reads `argocd-secret` live, and the new mtime invalidates existing admin sessions. |
| `server.secretkey` | Update `ARGOCD_K3S_SERVER_SECRETKEY` and rerun `--tags argocd_secrets`. | `kubectl -n argocd rollout restart deploy/argocd-server`. This invalidates all sessions and tokens. |
| Tailscale OAuth client | Create a new client (same scopes and tags). Update both `TAILSCALE_K3S_OPERATOR_OAUTH_*` keys. Update the operator's Secret (`roles/tailscale_k8s` or the operator-install path). Restart the operator Deployment. Revoke the old client. | operator Deployment. Existing proxies keep running; new devices use the new client. |
| BWS machine-account token | Create a new access token for the same machine account, switch the controller's `BWS_ACCESS_TOKEN` source, run a `--check` (pre-flight read), then revoke the old token in Bitwarden. | none. The token never lives in the cluster. |
| Repo / OIDC / notification secrets | Update the Bitwarden key and rerun `--tags argocd_secrets`. | repo creds: none. OIDC: argocd-server restart. Notifications: notifications controller restart. |

The repository's standing policy is 90-day rotation.

## 9. Rollback and removal

- Failed upgrade: `atomic: true` rolls a failed Helm upgrade back
  automatically. To roll back by hand:
  `helm -n argocd history argocd`, then
  `helm -n argocd rollback argocd <REVISION> --wait`. After a manual
  rollback, set `argocd_chart_version` back to the version that revision ran,
  or the next play run will re-upgrade.
- Removal:
  `ansible-playbook ... --tags argocd_remove -e argocd_remove_confirm=true`.
  It deletes the bootstrap Application (no cascade), then the Tailscale
  Ingress, which removes the `argocd` tailnet device; delete the stale device
  in the admin console if it lingers. Then it uninstalls the Helm release.
  The chart keeps its CRDs (`helm.sh/resource-policy: keep`).
  - `-e argocd_remove_crds=true` also deletes the three Argo CD CRDs, and
    with them every Application, ApplicationSet and AppProject in the
    cluster. Applications that carry the resources finalizer can hang
    without a controller. Delete or de-finalize them first.
  - `-e argocd_remove_namespace=true` deletes the namespace and with it the
    Ansible-delivered Secrets.
  - Removal never deletes anything in Bitwarden and never removes the
    Tailscale operator.

## 10. RBAC granted by the charts (rendered from the pinned versions)

- argo-cd 10.20.0 (`createClusterRoles: true`):
  - ClusterRole `argocd-application-controller`: `*/*/*`, plus every
    non-resource URL. This is cluster-admin-equivalent and is what lets Argo
    CD deploy anything.
  - ClusterRole `argocd-server`: delete/get/patch on all resources, update on
    `*/finalizers`, plus applications/applicationsets, pods/log, events, and
    create on `jobs` and `workflows`.
  - Namespaced Roles: secrets and configmaps CRUD for argocd-server, and read
    for the controller and applicationset.
  - NetworkPolicies for server, repo-server, controller and redis
    (`argocd-server` allows all ingress, which the Tailscale proxy needs).

  To narrow the controller to namespaces, run Argo CD namespaced
  (`createClusterRoles: false` plus cluster secrets that list namespaces).
  That is a deliberate follow-up, not the default.
- tailscale-operator 1.104.7 (only if this role installs it):
  - ClusterRole: services, ingresses and their status (CRUD), nodes (read),
    tailscale.com CRs (get/list/watch/update), CRDs (read), and
    ValidatingAdmissionPolicies (CRUD).
  - Role in `tailscale`: secrets, serviceaccounts, configmaps,
    statefulsets/deployments (CRUD), roles/rolebindings, and SA tokens.
  - Proxy pods run privileged (TUN device); the namespace is labelled PSA
    `privileged`.

## 11. Known limits and unverified items

- Not run against any live cluster, tailnet or Bitwarden project. Mocks
  prove the wiring, not interoperability.
- `bitwarden-sdk` response shapes come from the installed SDK 2.1.0 source
  (`schemas.py`, `bitwarden_client.py`), not from a live call.
- Native gRPC through the Tailscale L7 proxy is unverified; use `--grpc-web`.
- Operator-applied tags are set at first provisioning only. Changing
  `argocd_tailscale_tags` later needs the Ingress recreated (remove, then
  apply).
- Let's Encrypt issues the certificate on the first connection, so the first
  request can be slow or time out.
- `argocd_tailscale_allowed_tags` is a hand-kept mirror of the tailnet
  policy's tagOwners. The role cannot read the policy.
- Dex and notifications are off by default. If you enable them, also enable
  the matching readiness checks; the role adds those itself.
- With `argocd_bws_write_enabled=false`, the generated admin password exists
  only in the cluster's `argocd-initial-admin-secret` until you escrow it.
