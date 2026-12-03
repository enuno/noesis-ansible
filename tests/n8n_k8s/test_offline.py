"""Offline validation for the n8n Kubernetes deployment path.

These tests are deliberately non-mutating: no cluster, no Bitwarden writes, no
Helm release. They assert the properties that were the actual findings of the
chart/image review, so a future edit cannot silently reintroduce them.

Run:  python3 tests/n8n_k8s/test_offline.py
"""

import json
import os
import re
import subprocess
import sys

import yaml

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ROLE = os.path.join(REPO, "roles", "n8n_k8s")
DEFAULTS = os.path.join(ROLE, "defaults", "main.yml")
TASKS = os.path.join(ROLE, "tasks", "main.yml")
VALUES_TPL = os.path.join(ROLE, "templates", "values.yml.j2")
PLAYBOOK = os.path.join(REPO, "playbooks", "n8n-k8s.yml")
INV = os.path.join(REPO, "inventory", "n8n-k8s", "group_vars", "all.yml")

CHART_REF = "oci://ghcr.io/n8n-io/n8n-helm-chart/n8n"
CHART_VERSION = "1.19.0"
CHART_APP_VERSION = "2.47.4"
APP_VERSION = "2.47.5"
CHART_DIGEST = (
    "sha256:13b8065b5e3dc657800c300fee36e976f692bb1382930c2ff317944814762943"
)
IMAGE_DIGEST = (
    "sha256:e29e9cc965a16d07d989f115f729f8a1c7aff58688d4850247fa495d4d7aae2f"
)
RUNNER_DIGEST = (
    "sha256:1f53745aaaf08758f86c4653545799b6b77fcae354e037af65b34290c93fe28e"
)

failures = []
passes = 0


def check(name, cond, detail=""):
    global passes
    if cond:
        passes += 1
        print("  PASS  %s" % name)
    else:
        failures.append("%s %s" % (name, detail))
        print("  FAIL  %s %s" % (name, detail))


def read(path):
    with open(path) as fh:
        return fh.read()


def helm(*args):
    return subprocess.run(["helm", *args], capture_output=True, text=True, cwd=REPO)


defaults = yaml.safe_load(read(DEFAULTS))
tasks = read(TASKS)
values_tpl = read(VALUES_TPL)
playbook = read(PLAYBOOK)
inv = read(INV)

print("== version pins are coherent ==")
check("chart version pinned", defaults["n8n_k8s_chart_version"] == CHART_VERSION,
      defaults.get("n8n_k8s_chart_version"))
check("chart digest pinned", defaults["n8n_k8s_chart_digest"] == CHART_DIGEST,
      defaults.get("n8n_k8s_chart_digest"))
check("chart appVersion pinned",
      defaults["n8n_k8s_chart_app_version"] == CHART_APP_VERSION,
      defaults.get("n8n_k8s_chart_app_version"))
check("app version pinned", defaults["n8n_k8s_app_version"] == APP_VERSION,
      defaults.get("n8n_k8s_app_version"))
check("image tag equals app version",
      defaults["n8n_k8s_image_tag"] == defaults["n8n_k8s_app_version"],
      defaults.get("n8n_k8s_image_tag"))
check("image digest pinned",
      defaults["n8n_k8s_image_digest"] == IMAGE_DIGEST,
      defaults.get("n8n_k8s_image_digest"))
check("runner image digest pinned",
      defaults["n8n_k8s_runner_image_digest"] == RUNNER_DIGEST,
      defaults.get("n8n_k8s_runner_image_digest"))
check("chart ref is the official n8n OCI chart",
      defaults["n8n_k8s_chart_ref"] == CHART_REF,
      defaults.get("n8n_k8s_chart_ref"))
check("app version is on the chart's minor line",
      APP_VERSION.split(".")[:2] == CHART_APP_VERSION.split(".")[:2],
      "%s vs %s" % (APP_VERSION, CHART_APP_VERSION))
check("digests are 64-hex sha256",
      all(re.match(r"^sha256:[0-9a-f]{64}$", d) for d in (
          defaults["n8n_k8s_chart_digest"],
          defaults["n8n_k8s_image_digest"],
          defaults["n8n_k8s_runner_image_digest"])))
check("no floating latest tag",
      "latest" not in defaults["n8n_k8s_image_tag"])

print("\n== the digest pin is enforced, not decorative ==")
# Scope the check to the kubernetes.core.helm task itself. The digest also
# appears in the preflight task, so a whole-file substring check would keep
# passing even if the apply-time pin were removed.
helm_task = ""
for block in re.split(r"(?m)^- name: ", tasks):
    if "kubernetes.core.helm:" in block:
        helm_task = block
        break
check("helm task was found", bool(helm_task))
check("chart_ref is digest-pinned at apply time",
      '"{{ n8n_k8s_chart_ref }}@{{ n8n_k8s_chart_digest }}"' in helm_task)
check("chart_version is still passed alongside the digest",
      'chart_version: "{{ n8n_k8s_chart_version }}"' in helm_task)
check("preflight resolves chart metadata from the registry",
      "helm" in tasks and "show" in tasks and "chart" in tasks)
check("preflight asserts the resolved chart version",
      "n8n_k8s_chart_metadata" in tasks
      and "n8n_k8s_chart_version" in tasks)
check("preflight asserts the resolved chart appVersion",
      "n8n_k8s_chart_app_version" in tasks)
check("preflight asserts the digest resolves to the pinned version",
      "n8n_k8s_chart_digest_check" in tasks)
check("helm binary path is pinned and asserted",
      "n8n_k8s_helm_binary_path" in defaults and "n8n_k8s_helm_binary_path" in tasks)

print("\n== the deployed image is verified, not assumed ==")
check("post-deploy check reads the running pods",
      "kind: Pod" in tasks and "label_selectors" in tasks)
check("post-deploy check asserts the n8n image digest",
      "n8n_k8s_image_digest" in tasks and "imageID" in tasks)
check("post-deploy check asserts the runner image digest",
      "n8n_k8s_runner_image_digest" in tasks)
check("pod image list is flattened before matching imageID",
      "flatten" in tasks)

print("\n== secret handling ==")
check("encryption key is read from Bitwarden",
      "N8N_K3S_DEFAULT_ENCRYPTION_KEY" in defaults
      or "n8n_k8s_encryption_bw_key" in defaults)
check("runner token is read from Bitwarden",
      "n8n_k8s_runner_bw_key" in defaults)
check("secret values are never logged",
      "no_log: true" in tasks)
check("encryption key is not hardcoded in the repo",
      "N8N_ENCRYPTION_KEY:" not in values_tpl)
check("sandbox is default-off at the role layer",
      defaults["n8n_k8s_sandbox_enabled"] is False)
check("deployment inventory opts the sandbox service in",
      yaml.safe_load(inv).get("n8n_k8s_sandbox_enabled") is True)
check("sandbox API key uses the established Bitwarden key convention",
      defaults["n8n_k8s_sandbox_api_bw_key"] == "N8N_K3S_DEFAULT_SANDBOX_API_KEY")
check("sandbox mTLS tokens use the established Bitwarden key convention",
      defaults["n8n_k8s_sandbox_registration_bw_key"].startswith("N8N_K3S_DEFAULT_")
      and defaults["n8n_k8s_sandbox_runner_api_bw_key"].startswith("N8N_K3S_DEFAULT_"))
check("sandbox source commit and chart/app versions are pinned",
      defaults["n8n_k8s_sandbox_source_version"] == "61b2b2dc515daa892e651519cb8ce0ddd8730345"
      and defaults["n8n_k8s_sandbox_chart_version"] == "0.12.0"
      and defaults["n8n_k8s_sandbox_chart_digest"] == (
          "sha256:0839f21544f16c0307cbd00e19f13ef75ebd702779bfd7c29cc48e063c4dcc14")
      and defaults["n8n_k8s_sandbox_chart_app_version"] == "1.15.0"
      and defaults["n8n_k8s_sandbox_app_version"] == "1.16.0")
check("sandbox isolation defaults to sysbox and privileged is inventory opt-in",
      defaults["n8n_k8s_sandbox_isolation"] == "sysbox"
      and defaults["n8n_k8s_sandbox_acknowledge_privileged"] is False
      and yaml.safe_load(inv).get("n8n_k8s_sandbox_isolation") == "privileged"
      and yaml.safe_load(inv).get("n8n_k8s_sandbox_acknowledge_privileged") is True)
check("sandbox images and cert-manager chart are digest pinned",
      all(re.match(r"^sha256:[0-9a-f]{64}$", defaults[k]) for k in (
          "n8n_k8s_sandbox_api_image_index_digest",
          "n8n_k8s_sandbox_runner_image_index_digest",
          "n8n_k8s_sandbox_container_image_index_digest",
          "n8n_k8s_cert_manager_chart_digest")))
check("sandbox image tags are derived from their multi-arch index digests",
      all(defaults[k + "_image_tag"].strip().startswith("{{ n8n_k8s_sandbox_app_version }}@{{")
          and defaults[k + "_image_tag"].strip().endswith("_image_index_digest }}")
          for k in ("n8n_k8s_sandbox_api", "n8n_k8s_sandbox_runner", "n8n_k8s_sandbox_container")))
sandbox_ensure_script = read(os.path.join(ROLE, "files", "bw_ensure_sandbox_secrets.py"))
sandbox_secret_tasks = read(os.path.join(ROLE, "tasks", "sandbox-secrets.yml"))
check("sandbox credentials are generated and written through the SDK",
      "secrets.token_urlsafe(32)" in sandbox_ensure_script
      and "client.secrets().create(" in sandbox_ensure_script)
check("SDK helper keeps values in memory and never prints them",
      "print(value" not in sandbox_ensure_script
      and "stdout.write(value" not in sandbox_ensure_script
      and "no_log: true" in sandbox_secret_tasks)
check("sandbox credential write is controller-local and gated in check mode",
      "delegate_to: localhost" in sandbox_secret_tasks
      and "N8N_SANDBOX_BW_DRY_RUN" in sandbox_secret_tasks
      and "ansible_check_mode | ternary('true', 'false')" in sandbox_secret_tasks)

print("\n== values template ==")
check("image tag comes from the pinned variable",
      "n8n_k8s_image_tag" in values_tpl)
check("image repository comes from the pinned variable",
      "n8n_k8s_image_repository" in values_tpl)
check("task runner tag is not set separately, so it tracks image.tag",
      "taskRunners:" in values_tpl and "tag:" not in
      values_tpl.split("taskRunners:")[1].split("replicaCount")[0])
check("secret is referenced by name, not inlined",
      "existingSecret" in values_tpl and "N8N_ENCRYPTION_KEY" not in values_tpl)

print("\n== helm render against the pinned chart ==")
# Render the role's real values template so the render exercises what the
# role actually applies, instead of a hand-written approximation.
from jinja2 import Environment, FileSystemLoader


def _ansible_bool(value):
    """The Ansible `| bool` filter, for rendering the values template here."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("true", "yes", "on", "1")


# A FileSystemLoader is required, not optional: values.yml.j2 `{% include %}`s
# the starter kit partial, and a loaderless Environment raises TemplateNotFound.
env = Environment(loader=FileSystemLoader(os.path.join(ROLE, "templates")))
env.filters["bool"] = _ansible_bool
env.filters["to_json"] = lambda value: json.dumps(value)
env.globals["lookup"] = lambda kind, name: os.environ.get(name, "") if kind == "env" else None


def render_values(**overrides):
    """Render the role's real values template at a given variable layer."""
    ctx = dict(defaults)
    ctx["role_path"] = ROLE
    ctx.update(overrides)
    # Ansible resolves variables that reference other variables lazily; plain
    # Jinja does not. Without this pass, a default like
    # `"{{ n8n_k8s_hostname }}.{{ n8n_k8s_tailnet_domain }}"` reaches the
    # template verbatim and the render fails the "no unresolved markers" check
    # for a reason that would never occur under Ansible.
    for _ in range(5):
        changed = False
        for key, value in list(ctx.items()):
            if isinstance(value, str) and "{{" in value:
                resolved = env.from_string(value).render(**ctx)
                if resolved != value:
                    ctx[key] = resolved
                    changed = True
        if not changed:
            break
    return env.get_template("values.yml.j2").render(**ctx)


rendered_values = render_values()
check("values template renders with the role defaults",
      "{{" not in rendered_values, rendered_values[:200])
check("sandbox environment is absent when the role default is off",
      "N8N_INSTANCE_AI_SANDBOX_ENABLED" not in rendered_values)
values_file = os.path.join(REPO, "tests", "n8n_k8s", ".rendered-values.yml")
with open(values_file, "w") as fh:
    fh.write(rendered_values)

ref = "%s@%s" % (CHART_REF, CHART_DIGEST)
render = helm("template", "n8n", ref, "--version", CHART_VERSION,
              "-n", "n8n", "-f", values_file)
check("helm template renders", render.returncode == 0,
      render.stderr[-300:] if render.returncode else "")
if render.returncode == 0:
    out = render.stdout
    check("n8n image renders the pinned app version",
          "docker.n8n.io/n8nio/n8n:%s" % APP_VERSION in out)
    check("task runner image tracks the app version",
          "n8nio/runners:%s" % APP_VERSION in out)
    check("no placeholder encryption key is rendered",
          "change-me-to-a-long-random-key" not in out)
    check("ingress class is tailscale", "ingressClassName: tailscale" in out)
    check("chart version is stamped on rendered objects",
          "helm.sh/chart: n8n-%s" % CHART_VERSION in out)
    check("rendered values carry no unresolved template markers",
          "{{" not in out)
os.remove(values_file)

print("\n== sandbox-enabled n8n values render against the pinned chart ==")
sandbox_values = render_values(n8n_k8s_sandbox_enabled=True)
sandbox_values_file = os.path.join(REPO, "tests", "n8n_k8s", ".rendered-sandbox-values.yml")
with open(sandbox_values_file, "w") as fh:
    fh.write(sandbox_values)
sandbox_render = helm("template", "n8n", ref, "--version", CHART_VERSION,
                      "-n", "n8n", "-f", sandbox_values_file)
check("sandbox-enabled values render", sandbox_render.returncode == 0,
      sandbox_render.stderr[-300:] if sandbox_render.returncode else "")
check("sandbox-enabled environment is emitted only for the n8n deployment",
      "N8N_INSTANCE_AI_SANDBOX_ENABLED" in sandbox_render.stdout
      and "N8N_SANDBOX_SERVICE_URL" in sandbox_render.stdout)
if sandbox_render.returncode == 0:
    sandbox_docs = [d for d in yaml.safe_load_all(sandbox_render.stdout) if d]
    main_deployment = next((d for d in sandbox_docs
                            if d.get("kind") == "Deployment"
                            and d.get("metadata", {}).get("name") == "n8n-main"), None)
    check("n8n main Deployment is present in sandbox-enabled render",
          main_deployment is not None)
    if main_deployment:
        sandbox_env_map = {item["name"]: item for item in
                           main_deployment["spec"]["template"]["spec"]["containers"][0].get("env", [])}
        check("n8n Assistant selects the n8n-sandbox provider",
              sandbox_env_map.get("N8N_INSTANCE_AI_SANDBOX_PROVIDER", {}).get("value") == "n8n-sandbox")
        check("n8n sandbox API URL is private cluster DNS",
              sandbox_env_map.get("N8N_SANDBOX_SERVICE_URL", {}).get("value")
              == defaults["n8n_k8s_sandbox_api_url"].replace(
                  "{{ n8n_k8s_sandbox_fullname }}", defaults["n8n_k8s_sandbox_fullname"]
              ).replace("{{ n8n_k8s_sandbox_namespace }}", defaults["n8n_k8s_sandbox_namespace"]))
        key_ref = sandbox_env_map.get("N8N_SANDBOX_SERVICE_API_KEY", {}).get("valueFrom", {}).get("secretKeyRef", {})
        check("n8n sandbox API key comes from the runtime Secret",
              key_ref.get("name") == defaults["n8n_k8s_secret_name"]
              and key_ref.get("key") == "N8N_SANDBOX_SERVICE_API_KEY")
    check("n8n chart render contains no sandbox API key value",
          "n8n_k8s_sandbox_api_key" not in sandbox_render.stdout)
os.remove(sandbox_values_file)

print("\n== sandbox chart renders with the role values ==")
SANDBOX_CHART_REF = defaults["n8n_k8s_sandbox_chart_ref"]
SANDBOX_CHART_DIGEST = defaults["n8n_k8s_sandbox_chart_digest"]
SANDBOX_CHART_VERSION = defaults["n8n_k8s_sandbox_chart_version"]
sandbox_chart_values = env.get_template("sandbox-values.yml.j2").render(
    **{**defaults, "n8n_k8s_sandbox_isolation": "privileged",
       "n8n_k8s_sandbox_acknowledge_privileged": True,
       "n8n_k8s_sandbox_api_image_tag": "%s@%s" % (
           defaults["n8n_k8s_sandbox_app_version"],
           defaults["n8n_k8s_sandbox_api_image_index_digest"]),
       "n8n_k8s_sandbox_runner_image_tag": "%s@%s" % (
           defaults["n8n_k8s_sandbox_app_version"],
           defaults["n8n_k8s_sandbox_runner_image_index_digest"]),
       "n8n_k8s_sandbox_container_image_tag": "%s@%s" % (
           defaults["n8n_k8s_sandbox_app_version"],
           defaults["n8n_k8s_sandbox_container_image_index_digest"])})
check("sandbox values template has no unresolved markers", "{{" not in sandbox_chart_values)
sandbox_chart_file = os.path.join(REPO, "tests", "n8n_k8s", ".rendered-sandbox-chart.yml")
with open(sandbox_chart_file, "w") as fh:
    fh.write(sandbox_chart_values)
sandbox_chart_ref = "%s@%s" % (SANDBOX_CHART_REF, SANDBOX_CHART_DIGEST)
sandbox_chart_render = helm("template", "n8n-sandbox-service", sandbox_chart_ref,
                            "--version", SANDBOX_CHART_VERSION,
                            "-n", "n8n-sandbox", "-f", sandbox_chart_file)
check("sandbox chart helm template renders", sandbox_chart_render.returncode == 0,
      sandbox_chart_render.stderr[-400:] if sandbox_chart_render.returncode else "")
if sandbox_chart_render.returncode == 0:
    sout = sandbox_chart_render.stdout
    check("sandbox chart renders privileged runner",
          "privileged: true" in sout)
    check("privileged isolation does not force Kubernetes user namespaces",
          "hostUsers: false" not in sout)
    check("sandbox API Service stays ClusterIP", "type: ClusterIP" in sout)
    check("sandbox chart renders pinned image digests",
          defaults["n8n_k8s_sandbox_api_image_index_digest"] in sout
          and defaults["n8n_k8s_sandbox_runner_image_index_digest"] in sout)
    check("sandbox NetworkPolicy admits the n8n namespace",
          "kubernetes.io/metadata.name: n8n" in sout)
    check("sandbox chart does not enable Ingress",
          "kind: Ingress" not in sout)
os.remove(sandbox_chart_file)

print("\n== deployment target is explicit ==")
check("playbook targets the n8n group", "hosts: n8n_k8s" in playbook)
check("playbook is standalone, not wired into master-stack",
      "n8n_k8s" not in read(os.path.join(REPO, "playbooks", "master-stack.yml")))
check("kubeconfig and context are required",
      "n8n_k8s_kubeconfig" in playbook and "n8n_k8s_context" in playbook)
check("inventory keeps the n8n hostname",
      "n8n_k8s_hostname: n8n" in inv)
sandbox_install = read(os.path.join(ROLE, "tasks", "sandbox-install.yml"))
sandbox_preflight = read(os.path.join(ROLE, "tasks", "sandbox-oci-preflight.yml"))
sandbox_values_tpl = read(os.path.join(ROLE, "templates", "sandbox-values.yml.j2"))
check("sandbox installation is a gated task file included by the role",
      "file: sandbox-install.yml" in tasks and "n8n_k8s_sandbox_enabled | bool" in tasks)
check("sandbox chart is pinned by OCI digest rather than a git checkout",
      "n8n_k8s_sandbox_chart_ref }}@{{ n8n_k8s_sandbox_chart_digest" in sandbox_install
      and "n8n_k8s_sandbox_source_dir" not in sandbox_install
      and "n8n_k8s_sandbox_chart_digest" in sandbox_preflight)
check("privileged acknowledgement is inventory-gated",
      "n8n_k8s_sandbox_acknowledge_privileged" in sandbox_preflight
      and "acknowledgePrivileged:" in sandbox_values_tpl)
check("sysbox path still requests Kubernetes user namespaces",
      "hostUsers: false" in sandbox_values_tpl)
check("PSA privileged exception is confined to the separate sandbox namespace",
      "pod-security.kubernetes.io/enforce: privileged" in sandbox_install
      and "n8n_k8s_sandbox_namespace != n8n_k8s_namespace" in sandbox_preflight)
check("sandbox API stays ClusterIP-only with n8n-only HTTP ingress policy",
      "type: ClusterIP" in sandbox_values_tpl
      and "httpIngressFrom:" in sandbox_values_tpl
      and "kubernetes.io/metadata.name" in sandbox_values_tpl
      and "enabled: false" in sandbox_values_tpl)
check("sandbox runner and API have bounded resources and sandbox capacity",
      "n8n_k8s_sandbox_capacity" in sandbox_values_tpl
      and "n8n_k8s_sandbox_docker_data_size" in sandbox_values_tpl
      and "n8n_k8s_sandbox_runner_memory_limit" in sandbox_values_tpl)
check("sandbox auth Secret keys are explicit names, not chart placeholders",
      "runnerApiKey: runner-api-key" in sandbox_values_tpl
      and "runner-api-key:" in sandbox_install)
check("live API and runner containers are verified against their index digests",
      "n8n_k8s_sandbox_api_image_index_digest" in sandbox_install
      and "n8n_k8s_sandbox_runner_image_index_digest" in sandbox_install
      and "containerStatuses" in sandbox_install
      and "imageID" in sandbox_install)
check("API key is stored in the n8n runtime Secret and the sandbox Secret",
      "N8N_SANDBOX_SERVICE_API_KEY" in tasks
      and "runner-registration-token" in sandbox_install
      and "runner-api-keys" in sandbox_install)
check("post-deploy smoke test creates, executes and deletes an ephemeral sandbox",
      "n8n-sandbox-smoke-ok" in tasks
      and "ephemeral:true" in tasks
      and "method:\"DELETE\"" in tasks)

print("\n== starter kit: defaults are restrictive, inventory opts in ==")
inv_vars = yaml.safe_load(inv)
sk_assets = os.path.join(ROLE, "files", "starter-kit")
check("starter kit is OFF by role default",
      defaults["n8n_k8s_starter_kit_enabled"] is False)
check("deployment inventory opts the starter kit in",
      inv_vars.get("n8n_k8s_starter_kit_enabled") is True)
check("postgres stays off by default",
      defaults["n8n_k8s_starter_kit_postgres_enabled"] is False)
check("postgres adoption stays off by default",
      defaults["n8n_k8s_starter_kit_postgres_adopt"] is False)
check("inventory does not adopt postgres",
      inv_vars.get("n8n_k8s_starter_kit_postgres_adopt") is False)
check("ollama profile is a known compose profile",
      defaults["n8n_k8s_starter_kit_ollama_profile"] in ("cpu", "gpu-nvidia", "gpu-amd"))
check("every starter kit image is digest-pinned 64-hex",
      all(re.match(r"^sha256:[0-9a-f]{64}$", defaults[k]) for k in (
          "n8n_k8s_starter_kit_ollama_image_digest",
          "n8n_k8s_starter_kit_qdrant_image_digest",
          "n8n_k8s_starter_kit_postgres_image_digest")))
check("no starter kit image rides a floating tag",
      all("latest" not in defaults[k] for k in (
          "n8n_k8s_starter_kit_ollama_image",
          "n8n_k8s_starter_kit_qdrant_image",
          "n8n_k8s_starter_kit_postgres_image")))
# The vendored demo credentials hardcode these hostnames. If the service names
# drift, the credentials point at nothing and the demo workflow fails at run
# time with a connection error rather than at deploy time.
check("ollama service name matches the vendored credential URL",
      defaults["n8n_k8s_starter_kit_ollama_service"] == "ollama")
check("qdrant service name matches the vendored credential URL",
      defaults["n8n_k8s_starter_kit_qdrant_service"] == "qdrant")
check("the role refuses postgres adoption in its own preflight",
      "n8n_k8s_starter_kit_postgres_adopt" in tasks
      and "not (n8n_k8s_starter_kit_postgres_adopt | bool)" in tasks)

print("\n== starter kit: vendored demo data is usable with THIS instance's key ==")
wf_path = os.path.join(sk_assets, "workflows", "srOnR8PAY3u4RSwb.json")
check("demo workflow is vendored in the role", os.path.isfile(wf_path))
upstream_wf = os.path.expanduser(
    "~/tools/self-hosted-ai-starter-kit/n8n/demo-data/workflows/srOnR8PAY3u4RSwb.json")
if os.path.isfile(upstream_wf) and os.path.isfile(wf_path):
    check("vendored workflow is byte-identical to upstream",
          read(wf_path) == read(upstream_wf))
cred_expect = {
    "xHuYe0MDGOs9IpBW": ("ollamaApi", "baseUrl", "http://ollama:11434"),
    "sFfERYppMeBnFNeA": ("qdrantApi", "qdrantUrl", "http://qdrant:6333"),
}
for cid, (ctype, url_key, url) in cred_expect.items():
    path = os.path.join(sk_assets, "credentials", "%s.json" % cid)
    check("credential %s is vendored" % cid, os.path.isfile(path))
    if not os.path.isfile(path):
        continue
    cred = json.loads(read(path))
    check("credential %s keeps its upstream id" % cid, cred["id"] == cid)
    check("credential %s has type %s" % (cid, ctype), cred["type"] == ctype)
    # The decisive property: n8n only encrypts `data` when it is an OBJECT. A
    # string here is upstream's ciphertext, which was encrypted with the demo
    # key and is undecryptable under the Bitwarden-escrowed key this release
    # uses - the credential would exist in the UI and fail every request.
    is_plaintext = isinstance(cred["data"], dict)
    check("credential %s carries PLAINTEXT object data" % cid,
          is_plaintext, type(cred["data"]).__name__)
    # Guarded, not chained: a string `data` (upstream's ciphertext) must make
    # this report a clean FAIL, not crash the suite on .get and skip every
    # check after it.
    check("credential %s points at the in-cluster service" % cid,
          is_plaintext and cred["data"].get(url_key) == url,
          str(cred["data"])[:60])
readme = read(os.path.join(sk_assets, "README.md"))
check("vendored assets record the upstream revision they came from",
      defaults["n8n_k8s_starter_kit_upstream_commit"] in readme)
check("role asserts the vendored assets exist before deploying",
      "files/starter-kit" in tasks and "Require the vendored starter kit demo data" in tasks)

print("\n== starter kit: derived verification lists track the toggles ==")
role_vars = yaml.safe_load(read(os.path.join(ROLE, "vars", "main.yml")))
for key in ("n8n_k8s_starter_kit_expected_deployments",
            "n8n_k8s_starter_kit_expected_digests"):
    check("%s is derived, not hardcoded" % key,
          "n8n_k8s_starter_kit_ollama_enabled" in role_vars[key]
          and "n8n_k8s_starter_kit_postgres_enabled" in role_vars[key])

print("\n== starter kit: the values template renders the kit ==")
sk_values = render_values(**inv_vars)
check("starter kit values carry no unresolved markers", "{{" not in sk_values)
sk_doc = yaml.safe_load(sk_values)
sk_objects = sk_doc.get("extraObjects", [])
sk_names = [(o["kind"], o["metadata"]["name"]) for o in sk_objects]
check("ollama Deployment and Service are rendered",
      ("Deployment", "ollama") in sk_names and ("Service", "ollama") in sk_names, str(sk_names))
check("qdrant Deployment and Service are rendered",
      ("Deployment", "qdrant") in sk_names and ("Service", "qdrant") in sk_names, str(sk_names))
check("the demo import Job is rendered",
      any(k == "Job" for k, _ in sk_names), str(sk_names))
check("postgres is NOT rendered while it is opted out",
      ("Deployment", "postgres") not in sk_names, str(sk_names))
check("shared claim is rendered and mounted into n8n",
      ("PersistentVolumeClaim", defaults["n8n_k8s_starter_kit_shared_claim"]) in sk_names
      and any(m["mountPath"] == defaults["n8n_k8s_starter_kit_shared_mount_path"]
              for m in sk_doc.get("extraVolumeMounts", [])))
check("OLLAMA_HOST is injected into n8n",
      any(e["name"] == "OLLAMA_HOST" for e in sk_doc["config"]["extraEnv"]))
import_job = [o for o in sk_objects if o["kind"] == "Job"][0]
job_spec = import_job["spec"]["template"]["spec"]
check("import Job runs as a post-install/post-upgrade Helm hook",
      "post-upgrade" in import_job["metadata"]["annotations"]["helm.sh/hook"])
check("import Job writes the SAME claim the n8n Deployment mounts",
      any(v.get("persistentVolumeClaim", {}).get("claimName")
          == defaults["n8n_k8s_release_name"] for v in job_spec["volumes"]))
check("import Job receives the live encryption key from the n8n Secret",
      any(e.get("secretRef", {}).get("name") == defaults["n8n_k8s_secret_name"]
          for e in job_spec["containers"][0]["envFrom"]))
check("import Job keeps upstream's do-not-overwrite guard",
      "list:workflow --onlyId" in str(job_spec["containers"][0]["args"]))
# Two regressions found by deploying this for real, both of which presented as
# a SUCCESSFUL hook that imported nothing:
#
# 1. `n8n import:* --separate` validates its input with
#    fs.lstatSync(input).isDirectory(). A ConfigMap/projected volume whose item
#    paths contain a subdirectory makes that subdirectory a SYMLINK into
#    ..data, lstat does not follow symlinks, so the check is false.
# 2. n8n then logs "The argument to --input must be a directory" and RETURNS 0.
#    The Job reports success, Helm deletes the hook, and nothing was written.
job_mounts = {m["mountPath"] for m in job_spec["containers"][0]["volumeMounts"]}
check("import Job mounts the workflows directory as its own mount point",
      "/demo-data/workflows" in job_mounts, str(job_mounts))
check("import Job mounts the credentials directory as its own mount point",
      "/demo-data/credentials" in job_mounts, str(job_mounts))
check("import Job does NOT mount a parent dir whose children become symlinks",
      "/demo-data" not in job_mounts, str(job_mounts))
job_item_paths = [i["path"]
                  for v in job_spec["volumes"]
                  for i in (v.get("configMap", {}).get("items", []))]
check("no ConfigMap item path contains a subdirectory",
      job_item_paths and all("/" not in p for p in job_item_paths),
      str(job_item_paths))
job_script = str(job_spec["containers"][0]["args"])
check("import Job verifies the row landed instead of trusting exit 0",
      "srOnR8PAY3u4RSwb" in job_script and "exit 1" in job_script)

print("\n== starter kit: an existing caller is NOT changed (regression) ==")
# The decisive safety property for this change: with the kit off, the role must
# render exactly the release that is already deployed. Mutate the toggle and
# the extra keys must appear; leave it alone and they must not exist at all.
off_doc = yaml.safe_load(rendered_values)
check("kit-off render emits no extraObjects",
      "extraObjects" not in off_doc)
check("kit-off render emits no extra volumes or mounts",
      "extraVolumes" not in off_doc and "extraVolumeMounts" not in off_doc)
check("kit-off render keeps exactly the pre-existing extraEnv",
      off_doc["config"]["extraEnv"]
      == [{"name": "N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS", "value": "true"}],
      off_doc["config"]["extraEnv"])
check("kit-off render keeps n8n on sqlite",
      off_doc["database"]["type"] == "sqlite")
check("kit-on render also keeps n8n on sqlite",
      sk_doc["database"]["type"] == "sqlite")

print("\n== starter kit: helm renders the kit against the pinned chart ==")
sk_file = os.path.join(REPO, "tests", "n8n_k8s", ".rendered-sk-values.yml")
with open(sk_file, "w") as fh:
    fh.write(sk_values)
sk_render = helm("template", "n8n", ref, "--version", CHART_VERSION,
                 "-n", "n8n", "-f", sk_file)
check("helm template renders the starter kit", sk_render.returncode == 0,
      sk_render.stderr[-400:] if sk_render.returncode else "")
if sk_render.returncode == 0:
    sk_docs = [d for d in yaml.safe_load_all(sk_render.stdout) if d]
    pod_specs = {}
    for d in sk_docs:
        if d["kind"] in ("Deployment", "Job"):
            pod_specs[d["metadata"]["name"]] = d["spec"]["template"]["spec"]
    for name in ("ollama", "qdrant", "n8n-starter-kit-import"):
        check("%s pod template is rendered" % name, name in pod_specs)
    # The n8n namespace enforces Pod Security Standards `restricted`. A
    # workload that misses any of these is rejected at admission, so the
    # deploy fails rather than degrades - assert it before it ships.
    for name, spec in pod_specs.items():
        psc = spec.get("securityContext", {})
        conts = spec.get("containers", []) + spec.get("initContainers", [])
        check("%s satisfies PSS restricted" % name,
              psc.get("runAsNonRoot") is True
              and psc.get("runAsUser", 0) != 0
              and psc.get("seccompProfile", {}).get("type") == "RuntimeDefault"
              and all(c.get("securityContext", {}).get("allowPrivilegeEscalation") is False
                      and c.get("securityContext", {}).get("capabilities", {}).get("drop") == ["ALL"]
                      for c in conts),
              json.dumps(psc))
    images = [c["image"] for s in pod_specs.values()
              for c in s.get("containers", []) + s.get("initContainers", [])]
    check("ollama image is digest-pinned in the rendered manifest",
          any(defaults["n8n_k8s_starter_kit_ollama_image_digest"] in i for i in images), str(images))
    check("qdrant image is digest-pinned in the rendered manifest",
          any(defaults["n8n_k8s_starter_kit_qdrant_image_digest"] in i for i in images), str(images))
    check("no starter kit manifest carries an unresolved template marker",
          "{{" not in sk_render.stdout)
    check("ingress is still the tailscale class with the kit on",
          "ingressClassName: tailscale" in sk_render.stdout)
os.remove(sk_file)

print("\n== review fixes (PR #12) ==")
_k8s_tasks = yaml.safe_load(tasks)
_by_name = {x.get("name"): x for x in _k8s_tasks}
_pg = ["Read the starter kit PostgreSQL password id from Bitwarden project",
       "Fetch the starter kit PostgreSQL password from Bitwarden",
       "Add the starter kit PostgreSQL password to the n8n runtime Secret"]
check("the starter kit PostgreSQL password is fetched and merged into the Secret",
      all(n in _by_name for n in _pg)
      and "POSTGRES_PASSWORD" in str(_by_name.get(_pg[2], {}).get("ansible.builtin.set_fact")))
check("every PostgreSQL password task is no_log",
      all(_by_name.get(n, {}).get("no_log") is True for n in _pg))
check("the PostgreSQL password is read only when the kit's postgres is on",
      all("n8n_k8s_starter_kit_postgres_enabled | bool" in _by_name.get(n, {}).get("when", [])
          for n in _pg))
check("the password is merged before the Secret is delivered",
      [x.get("name") for x in _k8s_tasks].index(_pg[2])
      < [x.get("name") for x in _k8s_tasks].index("Deliver escrowed secrets to Kubernetes"))
_demo = _by_name.get("Require the starter kit import to have landed or deliberately skipped", {})
check("the demo assertion accepts the hook's deliberate skip",
      "srOnR8PAY3u4RSwb" not in str(_demo.get("ansible.builtin.assert", {}).get("that"))
      and "Require the demo workflow to be present in the instance" not in _by_name)

print("\n== summary ==")
print("passed=%d failed=%d" % (passes, len(failures)))
if failures:
    for f in failures:
        print(" - %s" % f)
    sys.exit(1)
print("OK")
sys.exit(0)
