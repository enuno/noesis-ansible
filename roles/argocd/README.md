# roles/argocd

Argo CD on an existing Kubernetes cluster (upstream k8s or k3s). It is reachable
only on the tailnet through the Tailscale Kubernetes Operator, and every secret
it uses is read from (and, if you opt in, escrowed to) Bitwarden Secrets Manager.

- Entry point: `playbooks/argocd-k8s.yml`
- Inventory: `inventory/argocd-k8s/`
- Runbook: `docs/argocd-k8s-runbook.md` covers prerequisites, apply order,
  rotation and removal.
- Offline suite: `python3 tests/argocd/test_offline.py`

## Execution model

`kubernetes.core` runs on the Ansible control node, against
`argocd_kubeconfig` + `argocd_context`. Both are required and have no
default, so the role never falls back to the current kubectl context. The
Bitwarden helper (`files/argocd_bws.py`) also runs on the controller. It reads
`BWS_ACCESS_TOKEN` from the environment, and every request travels on stdin.

## Phases and tags

| Order | Task file | Tags | Mutates |
| --- | --- | --- | --- |
| 0 | `meta: end_host` unless `argocd_enabled` | all | no |
| 1 | `validate-inputs.yml` | all deploy tags | no |
| 2 | `preflight-cluster.yml` | all deploy tags | no (read) |
| 3 | `secrets-read.yml` (Bitwarden pre-flight) | all deploy tags | no (read) |
| 4 | `tailscale-operator.yml` (opt-in, only if absent) | `argocd`, `argocd_tailscale` | cluster |
| 5 | `secrets-deliver.yml` | `argocd`, `argocd_install`, `argocd_secrets` | cluster |
| 6 | `install.yml` (Helm + readiness) | `argocd`, `argocd_install` | cluster |
| 7 | `secrets-writeback.yml` (opt-in write) | `argocd`, `argocd_install`, `argocd_secrets` | Bitwarden, cluster (opt-in delete) |
| 8 | `expose.yml` (Tailscale Ingress) | `argocd`, `argocd_tailscale` | cluster |
| 9 | `bootstrap.yml` (opt-in) | `argocd`, `argocd_install` | cluster |
| 10 | `validate.yml` | `argocd`, `argocd_validate`, `argocd_tailscale` | no (read) |
| - | `remove.yml` | `argocd_remove` (+`never`) | cluster |

Phases 1–3 run under every deploy tag, so even a tag-filtered run passes
the input, cluster and Bitwarden pre-flights before it changes anything.

## Key variables

The full commented list is in `defaults/main.yml`.

| Variable | Default | Notes |
| --- | --- | --- |
| `argocd_enabled` | `false` | master switch |
| `argocd_kubeconfig`, `argocd_context` | `""` | required |
| `argocd_cluster_flavor` | `""` | `k8s` or `k3s`, checked against node kubeletVersion |
| `argocd_namespace` / `argocd_create_namespace` | `argocd` / `true` | |
| `argocd_release_name` | `argocd` | also `fullnameOverride` |
| `argocd_chart_version` / `argocd_app_version` | `10.20.0` / `v3.6.3` | exact pins |
| `argocd_helm_values` | `{}` | merged over safe defaults, then guarded keys re-asserted |
| `argocd_helm_wait` / `argocd_helm_timeout` | `true` / `600` | |
| `argocd_server_backend_tls` | `false` | see "TLS mode" in the runbook |
| `argocd_tailscale_hostname` | `argocd` | → `https://argocd.<tailnet>.ts.net` |
| `argocd_tailscale_tailnet_domain` | `""` | required when exposing |
| `argocd_tailscale_tags` / `argocd_tailscale_allowed_tags` | `[tag:k8s]` | tags must be a subset of the allowed list |
| `argocd_tailscale_proxy_class` | `""` | optional ProxyClass |
| `argocd_tailscale_operator_install` | `false` | installs the pinned chart only when the operator is absent |
| `argocd_bws_project_id` | `""` | required UUID |
| `argocd_bws_secret_keys` | `ARGOCD_K3S_*`, `TAILSCALE_K3S_*` | logical name → Bitwarden key |
| `argocd_bws_write_enabled` | `false` | escrow of the generated admin credential |
| `argocd_delete_initial_admin_secret` | `false` | runs only after a verified escrow |
| `argocd_secrets_delivery` | `ansible` | only implemented option |
| `argocd_bootstrap_enabled` | `false` | app-of-apps Application |
| `argocd_remove_confirm` / `argocd_remove_crds` | `false` / `false` | removal gates |

## Guarantees enforced by assertions

- The argocd-server Service stays ClusterIP. The play creates no chart
  Ingress, Route, Gateway resource, LoadBalancer or NodePort, even through
  `argocd_helm_values`.
- No `tailscale.com/funnel` annotation is allowed, either in inputs or on
  the live Ingress.
- `argocd-secret` is Ansible-owned (`configs.secret.createSecret: false`), so
  the admin bcrypt hash never enters Helm release values.
- Every task that handles a secret value runs with `no_log: true`. Tasks that
  write Secret objects also set `diff: false`.
- Secret values never go on a process argv. The helper is called with
  `[python, helper]` and receives values on stdin.
- The play does not create or change Bitwarden projects, machine accounts or
  access policies, and it does not edit the tailnet policy.

## Handlers

None. Argo CD reloads `argocd-cm`, `argocd-cmd-params-cm` changes roll through
Helm, and Secret changes that need a restart are listed in the runbook's
rotation section rather than restarted implicitly.
