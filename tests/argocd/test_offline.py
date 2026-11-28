#!/usr/bin/env python3
"""Offline validation for roles/argocd and playbooks/argocd-k8s.yml.

Run: python3 tests/argocd/test_offline.py

What this proves: the role's own task files, templates and Jinja expressions
behave as intended against the REAL ansible-playbook engine, the real helper
code, and (when the network allows) the real pinned argo-cd chart rendered by
`helm template`. Bitwarden is MOCKED (tests/argocd/fake_bws.py and an
in-process fake SDK client). Nothing here contacts a cluster, a tailnet, or a
Bitwarden vault, so a green run does NOT prove Bitwarden, Tailscale or
cluster interoperability, a working deployment, or idempotency against a
live cluster.
"""
import base64
import copy
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile

import yaml

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ROLE = os.path.join(REPO, "roles", "argocd")
TASKS = os.path.join(ROLE, "tasks")
PLAYBOOK = os.path.join(REPO, "playbooks", "argocd-k8s.yml")
INV_DIR = os.path.join(REPO, "inventory", "argocd-k8s")
INV_VARS = os.path.join(INV_DIR, "group_vars", "all.yml")
HELPER = os.path.join(ROLE, "files", "argocd_bws.py")
FAKE = os.path.join(REPO, "tests", "argocd", "fake_bws.py")
SENTINEL = "SENTINEL-SECRET-4f1c9a"   # must never appear in any Ansible output

failures = []
passes = 0
skips = []


def check(name, cond, detail=""):
    global passes
    if cond:
        passes += 1
        print("  PASS  %s" % name)
    else:
        failures.append("%s %s" % (name, detail))
        print("  FAIL  %s %s" % (name, str(detail)[:1500]))


def skip(name, why):
    skips.append(name)
    print("  SKIP  %s (%s)" % (name, why))


def load(path):
    with open(path) as fh:
        return yaml.safe_load(fh)


def read(path):
    with open(path) as fh:
        return fh.read()


def walk_tasks(tasks):
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            if key in task:
                yield from walk_tasks(task[key])


def task_by_name(path, name):
    for task in walk_tasks(load(path)):
        if task.get("name") == name:
            return task
    raise KeyError("%s: no task named %r" % (path, name))


SCRATCH = tempfile.mkdtemp(prefix="argocd-offline-")
CFG = os.path.join(SCRATCH, "ansible.cfg")
with open(CFG, "w") as fh:
    fh.write("[defaults]\nroles_path=%s\ninterpreter_python=auto_silent\nnocows=1\n"
             "stdout_callback=default\n" % os.path.join(REPO, "roles"))


def run_play(tasks, extra_vars=None, env_extra=None, verbose="-vvv", name="t"):
    """Run a localhost play whose tasks we assemble; return (rc, output)."""
    play = [{"name": "argocd offline harness", "hosts": "localhost", "connection": "local",
             "gather_facts": False, "vars": {"ansible_python_interpreter": sys.executable},
             "tasks": tasks}]
    path = os.path.join(SCRATCH, "%s.yml" % name)
    with open(path, "w") as fh:
        yaml.safe_dump(play, fh, sort_keys=False)
    vars_path = os.path.join(SCRATCH, "%s-vars.json" % name)
    with open(vars_path, "w") as fh:
        json.dump(extra_vars or {}, fh)
    env = dict(os.environ, ANSIBLE_CONFIG=CFG, ANSIBLE_NOCOLOR="1",
               ANSIBLE_DEPRECATION_WARNINGS="0", ANSIBLE_LOCALHOST_WARNING="0")
    env.update(env_extra or {})
    cmd = ["ansible-playbook", "-i", "localhost,", path, "-e", "@" + vars_path]
    if verbose:
        cmd.append(verbose)
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=REPO)
    return proc.returncode, proc.stdout + proc.stderr


def role_tasks(tasks_from, extra=None):
    task = {"name": "include %s" % tasks_from,
            "ansible.builtin.include_role": {"name": "argocd", "tasks_from": tasks_from}}
    if extra:
        task.update(extra)
    return task


BASE_VARS = {
    "argocd_enabled": True,
    "argocd_kubeconfig": "/nonexistent/kubeconfig",
    "argocd_context": "test",
    "argocd_cluster_flavor": "k3s",
    "argocd_tailscale_tailnet_domain": "tail0000.ts.net",
    "argocd_bws_project_id": "72974d0e-81af-4678-bab7-b46000985859",
}


# ---------------------------------------------------------------------------
print("== pins and defaults ==")
defaults = load(os.path.join(ROLE, "defaults", "main.yml"))
# Tasks extracted from a role file run outside the role, so they need the
# role defaults supplied explicitly (minus role_path-relative paths).
HARNESS_VARS = {k: v for k, v in defaults.items() if "role_path" not in str(v)}
HARNESS_VARS.update(BASE_VARS)
inv = load(INV_VARS)
check("role default-off", defaults["argocd_enabled"] is False)
check("inventory default-off", inv["argocd_enabled"] is False)
check("chart pinned 10.20.0", defaults["argocd_chart_version"] == "10.20.0")
check("app pinned v3.6.3", defaults["argocd_app_version"] == "v3.6.3")
check("chart repo is argo-helm", defaults["argocd_chart_repo_url"] == "https://argoproj.github.io/argo-helm")
check("operator chart pinned 1.104.7", defaults["argocd_tailscale_operator_chart_version"] == "1.104.7")
check("operator install default-off", defaults["argocd_tailscale_operator_install"] is False)
check("write path default-off", defaults["argocd_bws_write_enabled"] is False and inv["argocd_bws_write_enabled"] is False)
check("initial secret delete default-off", defaults["argocd_delete_initial_admin_secret"] is False)
check("bootstrap default-off", defaults["argocd_bootstrap_enabled"] is False)
check("remove refuses by default", defaults["argocd_remove_confirm"] is False and defaults["argocd_remove_crds"] is False)
check("inventory pins match role", inv["argocd_chart_version"] == defaults["argocd_chart_version"]
      and inv["argocd_app_version"] == defaults["argocd_app_version"])
check("no kubeconfig/context defaults", defaults["argocd_kubeconfig"] == "" and defaults["argocd_context"] == ""
      and inv["argocd_kubeconfig"] == "" and inv["argocd_context"] == "")
check("tailscale hostname default argocd", defaults["argocd_tailscale_hostname"] == "argocd")
check("tailscale tags default tag:k8s", defaults["argocd_tailscale_tags"] == ["tag:k8s"])
check("bws keys follow SERVICE_K3S_ pattern",
      all(v.startswith(("ARGOCD_K3S_", "TAILSCALE_K3S_")) for v in defaults["argocd_bws_secret_keys"].values()))
role_text = "\n".join(read(os.path.join(dp, f)) for dp, _, fs in os.walk(ROLE) for f in fs
                      if f.endswith((".yml", ".j2")))
check("no version or tag pinned to 'latest' in the role",
      not re.search(r'(version|tag)\S*\s*:\s*["\']?latest', role_text, re.I))
check("no bws CLI write (value on argv) in the role", "secret create" not in role_text
      and "secret edit" not in role_text)
check("token never a role variable", "argocd_bws_access_token" not in role_text)

print("\n== no_log / diff discipline (static) ==")
SENSITIVE = ("argocd_bws['values']", "argocd_bws_resolve.stdout", "argocd_initial_admin.resources",
             "argocd_secret_live.resources", "argocd_kubeconfig_raw", "argocd_secret_data",
             "b64decode", "'op': 'upsert'")
for fname in sorted(os.listdir(TASKS)):
    for task in walk_tasks(load(os.path.join(TASKS, fname))):
        if "block" in task:
            continue
        text = yaml.safe_dump(task)
        uses_secret = any(s in text for s in SENSITIVE)
        is_secret_obj = "kind: Secret" in text and "kubernetes.core.k8s" in task and \
            task["kubernetes.core.k8s"].get("state") == "present"
        if "ansible.builtin.assert" in task:
            # assert prints only the expression SOURCE and fail_msg, never the
            # evaluated variables, so it may run without no_log (keeping its
            # message visible) as long as fail_msg carries no value.
            msg = str(task["ansible.builtin.assert"].get("fail_msg", ""))
            check("assert message carries no values: %s / %s" % (fname, task.get("name")),
                  not any(s in msg for s in ("argocd_bws['values']", ".data.", "b64decode", "kubeconfig_raw")))
        elif uses_secret or is_secret_obj:
            check("no_log: %s / %s" % (fname, task.get("name")), task.get("no_log") is True)
        if is_secret_obj:
            check("diff off: %s / %s" % (fname, task.get("name")), task.get("diff") is False)
        if "ansible.builtin.debug" in task:
            check("debug carries no values: %s / %s" % (fname, task.get("name")),
                  "argocd_bws['values']" not in text and ".data.password" not in text)
        if "ansible.builtin.command" in task and "argocd_bws_helper" in text:
            argv = task["ansible.builtin.command"].get("argv", [])
            check("helper argv is [python, helper] only: %s" % task.get("name"),
                  argv == ["{{ argocd_bws_python }}", "{{ argocd_bws_helper }}"]
                  and "stdin" in task["ansible.builtin.command"])
            check("helper runs on controller: %s" % task.get("name"),
                  task.get("delegate_to") == "localhost" and task.get("become") is False)

print("\n== Tailscale-only exposure (static) ==")
ing_tmpl = read(os.path.join(ROLE, "templates", "tailscale-ingress.yml.j2"))
check("ingress template has no funnel", "funnel" not in ing_tmpl)
code_only = "\n".join(l for l in role_text.splitlines() if not l.lstrip().startswith("#"))
check("no LoadBalancer/NodePort Service in role", not re.search(r"type:\s*[\"']?(LoadBalancer|NodePort)", code_only))

# ---------------------------------------------------------------------------
print("\n== playbook structure ==")
syntax = subprocess.run(["ansible-playbook", "--syntax-check", "-i", os.path.join(INV_DIR, "hosts.ini"), PLAYBOOK],
                        capture_output=True, text=True, cwd=REPO, env=dict(os.environ, ANSIBLE_CONFIG=CFG))
check("syntax-check", syntax.returncode == 0, syntax.stdout + syntax.stderr)
check("no duplicate-key warning", "duplicate" not in (syntax.stdout + syntax.stderr).lower())
pb = load(PLAYBOOK)
check("deploy play carries no inherited tags", "tags" not in pb[0])
check("remove play is tagged never", set(pb[1]["tags"]) == {"argocd_remove", "never"})
listed = subprocess.run(["ansible-playbook", "--list-tasks", "--tags", "argocd_tailscale", "-i",
                         os.path.join(INV_DIR, "hosts.ini"), PLAYBOOK], capture_output=True, text=True,
                        cwd=REPO, env=dict(os.environ, ANSIBLE_CONFIG=CFG)).stdout
check("tag argocd_tailscale excludes the Helm install", "Install or upgrade the Argo CD Helm release" not in listed)
check("tag argocd_tailscale includes the Ingress", "Apply the Tailscale Ingress for argocd-server" in listed)
check("tag argocd_tailscale keeps the Bitwarden pre-flight", "Pre-flight and resolve Bitwarden secrets" in listed)
listed_rm = subprocess.run(["ansible-playbook", "--list-tasks", "-i", os.path.join(INV_DIR, "hosts.ini"), PLAYBOOK],
                           capture_output=True, text=True, cwd=REPO, env=dict(os.environ, ANSIBLE_CONFIG=CFG)).stdout
check("removal not reachable without its tag", "Uninstall the Argo CD Helm release" not in listed_rm)

rc, out = run_play([role_tasks("main.yml")], {"argocd_enabled": False}, verbose="", name="noop")
check("disabled role is a no-op (ends host, changed=0)", rc == 0 and "changed=0" in out
      and "Require an explicit" not in out, out[-800:])

# ---------------------------------------------------------------------------
print("\n== validate-inputs (real Ansible, no I/O) ==")
dump_values = {"name": "dump rendered values",
               "ansible.builtin.copy": {"content": "{{ argocd_rendered_values | to_nice_json }}",
                                        "dest": os.path.join(SCRATCH, "rendered-values.json"),
                                        "mode": "0600"}}
rc, out = run_play([role_tasks("validate-inputs.yml"), dump_values], BASE_VARS, verbose="", name="vi-ok")
check("baseline inputs accepted", rc == 0, out[-1500:])
cases = [
    ("funnel annotation refused", {"argocd_tailscale_ingress_annotations": {"tailscale.com/funnel": "true"}}, "Funnel"),
    ("LoadBalancer override refused", {"argocd_helm_values": {"server": {"service": {"type": "LoadBalancer"}}}}, "guarded key"),
    ("NodePort override refused", {"argocd_helm_values": {"server": {"service": {"type": "NodePort"}}}}, "guarded key"),
    ("chart Ingress override refused", {"argocd_helm_values": {"server": {"ingress": {"enabled": True}}}}, "guarded key"),
    ("HTTPRoute override refused", {"argocd_helm_values": {"server": {"httproute": {"enabled": True}}}}, "guarded key"),
    ("chart-owned argocd-secret refused", {"argocd_helm_values": {"configs": {"secret": {"createSecret": True}}}}, "guarded key"),
    ("admin hash in Helm values refused",
     {"argocd_helm_values": {"configs": {"secret": {"argocdServerAdminPassword": "$2a$10$x"}}}}, "guarded key"),
    ("url override refused", {"argocd_helm_values": {"configs": {"cm": {"url": "https://evil.example"}}}}, "guarded key"),
    ("tag outside allowed list refused", {"argocd_tailscale_tags": ["tag:prod"]}, "argocd_tailscale_allowed_tags"),
    ("malformed tag refused", {"argocd_tailscale_tags": ["k8s"], "argocd_tailscale_allowed_tags": ["k8s"]}, "tag:<name>"),
    ("reserved hostname refused", {"argocd_tailscale_hostname": "tailscale-operator"}, "reserved"),
    ("non-ts.net domain refused", {"argocd_tailscale_tailnet_domain": "example.com"}, ".ts.net"),
    ("inline repo password refused",
     {"argocd_repositories": [{"name": "r", "url": "https://git.example/r.git", "password": "x"}]}, "Bitwarden key"),
    ("user:pass@ repo URL refused",
     {"argocd_repositories": [{"name": "r", "url": "https://u:p@git.example/r.git", "password_bws_key": "K"}]},
     "Bitwarden key"),
    ("percent-encoded userinfo refused",
     {"argocd_repositories": [{"name": "r", "url": "https://user%3Apass@git.example/r.git", "password_bws_key": "K"}]},
     "Bitwarden key"),
    ("token-only https userinfo refused",
     {"argocd_repositories": [{"name": "r", "url": "https://ghp_token@github.com/o/r.git", "password_bws_key": "K"}]},
     "Bitwarden key"),
    ("ssh user:pass refused",
     {"argocd_repositories": [{"name": "r", "url": "ssh://git:pw@git.example/r.git", "ssh_private_key_bws_key": "K"}]},
     "Bitwarden key"),
    ("bootstrap URL userinfo refused",
     {"argocd_bootstrap_enabled": True, "argocd_bootstrap_path": "apps",
      "argocd_bootstrap_repo_url": "https://u%40x@git.example/r.git"}, "Embedded credentials"),
    ("sm-operator delivery refused", {"argocd_secrets_delivery": "sm-operator"}, "read-only"),
    ("'latest' chart refused", {"argocd_chart_version": "latest"}, "exact pins"),
    ("empty context refused", {"argocd_context": ""}, "never falls back"),
    ("unknown flavor refused", {"argocd_cluster_flavor": "eks"}, "explicitly"),
    ("bad project id refused", {"argocd_bws_project_id": "not-a-uuid"}, "UUID"),
    ("lowercase bws key refused", {"argocd_bws_secret_keys": dict(defaults["argocd_bws_secret_keys"], preflight="lower")}, "UPPER_SNAKE"),
    ("bootstrap without repo refused", {"argocd_bootstrap_enabled": True}, "argocd_bootstrap_repo_url"),
]
for label, overrides, needle in cases:
    rc, out = run_play([role_tasks("validate-inputs.yml")], dict(BASE_VARS, **overrides), verbose="",
                       name="vi-" + str(abs(hash(label)) % 10 ** 8))
    check(label, rc != 0 and needle in out, out[-600:])

rendered_path = os.path.join(SCRATCH, "rendered-values.json")
if not os.path.exists(rendered_path):
    print("FATAL: baseline validate-inputs produced no rendered values; later sections depend on it")
    sys.exit(1)
rendered = json.load(open(rendered_path))
rc, out = run_play([role_tasks("validate-inputs.yml")], dict(BASE_VARS, argocd_repositories=[
    {"name": "r", "url": "ssh://git@github.com/enuno/gitops.git", "ssh_private_key_bws_key": "K"}]),
    verbose="", name="vi-sshuser")
check("ssh://git@ bare user name accepted", rc == 0, out[-600:])
check("values: ClusterIP", rendered["server"]["service"]["type"] == "ClusterIP")
check("values: server.insecure true (Tailscale terminates TLS)", rendered["configs"]["params"]["server.insecure"] == "true")
check("values: url is the tailnet URL", rendered["configs"]["cm"]["url"] == "https://argocd.tail0000.ts.net")
check("values: createSecret false", rendered["configs"]["secret"]["createSecret"] is False)
check("values: dex off by default", rendered["dex"]["enabled"] is False)
check("values: fullnameOverride", rendered["fullnameOverride"] == "argocd")
rc, out = run_play([role_tasks("validate-inputs.yml"), dump_values],
                   dict(BASE_VARS, argocd_server_backend_tls=True), verbose="", name="vi-tls")
rendered_tls = json.load(open(rendered_path)) if rc == 0 else {}
check("backend-TLS mode keeps server.insecure false",
      rc == 0 and rendered_tls["configs"]["params"]["server.insecure"] == "false", out[-600:])

# ---------------------------------------------------------------------------
print("\n== helm template of the pinned chart with the role's values ==")
values_path = os.path.join(SCRATCH, "values.yml")
with open(values_path, "w") as fh:
    yaml.safe_dump(rendered, fh)
tmpl = subprocess.run(["helm", "template", "argocd", "argo-cd", "--repo", defaults["argocd_chart_repo_url"],
                       "--version", defaults["argocd_chart_version"], "-n", "argocd", "-f", values_path],
                      capture_output=True, text=True)
if tmpl.returncode != 0 and ("dial" in tmpl.stderr or "no such host" in tmpl.stderr or "timeout" in tmpl.stderr):
    skip("helm template", "chart repository unreachable: " + tmpl.stderr.strip()[:120])
else:
    check("helm template renders", tmpl.returncode == 0, tmpl.stderr[:600])
    docs = [d for d in yaml.safe_load_all(tmpl.stdout) if d]
    kinds = {(d["kind"], d["metadata"]["name"]) for d in docs}
    svc = [d for d in docs if d["kind"] == "Service"]
    check("rendered: every Service ClusterIP", all(d["spec"].get("type", "ClusterIP") == "ClusterIP" for d in svc))
    check("rendered: no Ingress/HTTPRoute/GRPCRoute", not any(k in ("Ingress", "HTTPRoute", "GRPCRoute", "ListenerSet")
                                                              for k, _ in kinds))
    check("rendered: chart does not own argocd-secret", ("Secret", "argocd-secret") not in kinds)
    cmd_params = next((d for d in docs if d["kind"] == "ConfigMap"
                       and d["metadata"]["name"] == "argocd-cmd-params-cm"), {"data": {}})
    check("rendered: server.insecure 'true'", cmd_params["data"].get("server.insecure") == "true")
    cm = next((d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "argocd-cm"), {"data": {}})
    check("rendered: argocd-cm url", cm["data"].get("url") == "https://argocd.tail0000.ts.net")
    for kind, name in [("Deployment", "argocd-server"), ("Deployment", "argocd-repo-server"),
                       ("StatefulSet", "argocd-application-controller"), ("Deployment", "argocd-redis"),
                       ("Deployment", "argocd-applicationset-controller")]:
        check("rendered: %s/%s matches readiness name" % (kind, name), (kind, name) in kinds)
    check("rendered: dex absent by default", ("Deployment", "argocd-dex-server") not in kinds)
    server_svc = next((d for d in svc if d["metadata"]["name"] == "argocd-server"), {"spec": {"ports": []}})
    check("rendered: argocd-server has ports named http and https",
          {p.get("name") for p in server_svc["spec"]["ports"]} >= {"http", "https"})
    with open(os.path.join(SCRATCH, "rendered-manifests.yml"), "w") as fh:
        fh.write(tmpl.stdout)

# ---------------------------------------------------------------------------
print("\n== Tailscale Ingress and bootstrap templates (real Ansible) ==")
compose = task_by_name(os.path.join(TASKS, "expose.yml"), "Compose the Ingress annotations")
render_ing = {"name": "render ingress", "ansible.builtin.copy": {
    "content": "{{ lookup('ansible.builtin.template', '%s') }}" % os.path.join(ROLE, "templates", "tailscale-ingress.yml.j2"),
    "dest": os.path.join(SCRATCH, "ingress.yml"), "mode": "0600"}}
for mode, port in ((False, "http"), (True, "https")):
    rc, out = run_play([compose, render_ing], dict(HARNESS_VARS, argocd_server_backend_tls=mode,
                                                   argocd_tailscale_proxy_class="argocd-proxies"),
                       verbose="", name="ing-%s" % port)
    ing = load(os.path.join(SCRATCH, "ingress.yml")) if rc == 0 else {}
    check("ingress renders (backend %s)" % port, rc == 0, out[-600:])
    if rc == 0:
        check("ingress class tailscale (%s)" % port, ing["spec"]["ingressClassName"] == "tailscale")
        check("ingress tls.hosts == [argocd] (%s)" % port, ing["spec"]["tls"] == [{"hosts": ["argocd"]}])
        check("ingress has no rule host (%s)" % port, "host" not in ing["spec"]["rules"][0])
        backend = ing["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
        check("ingress backend argocd-server:%s" % port, backend == {"name": "argocd-server", "port": {"name": port}})
        ann = ing["metadata"]["annotations"]
        check("ingress tags annotation (%s)" % port, ann.get("tailscale.com/tags") == "tag:k8s")
        check("ingress proxy-class annotation (%s)" % port, ann.get("tailscale.com/proxy-class") == "argocd-proxies")
        check("ingress has no funnel (%s)" % port, not any("funnel" in k for k in ann))

render_app = {"name": "render app", "ansible.builtin.copy": {
    "content": "{{ lookup('ansible.builtin.template', '%s') }}" % os.path.join(ROLE, "templates", "bootstrap-application.yml.j2"),
    "dest": os.path.join(SCRATCH, "app.yml"), "mode": "0600"}}
rc, out = run_play([render_app], dict(BASE_VARS, argocd_namespace="argocd", argocd_bootstrap_name="bootstrap",
                                      argocd_bootstrap_project="default",
                                      argocd_bootstrap_repo_url="https://github.com/enuno/example.git",
                                      argocd_bootstrap_target_revision="HEAD", argocd_bootstrap_path="apps",
                                      argocd_bootstrap_destination_server="https://kubernetes.default.svc",
                                      argocd_bootstrap_destination_namespace="argocd",
                                      argocd_bootstrap_automated=False), verbose="", name="app")
app = load(os.path.join(SCRATCH, "app.yml")) if rc == 0 else {}
check("bootstrap Application renders", rc == 0 and app.get("kind") == "Application", out[-600:])
check("bootstrap is manual-sync by default", rc == 0 and "syncPolicy" not in app.get("spec", {}))

# ---------------------------------------------------------------------------
print("\n== Bitwarden read path against the MOCK helper ==")
fixture = os.path.join(SCRATCH, "bws-fixture.json")
bws_log = os.path.join(SCRATCH, "bws-log.jsonl")


def write_fixture(data):
    with open(fixture, "w") as fh:
        json.dump(data, fh)


mock_env = {"BWS_ACCESS_TOKEN": "dummy-token-not-real", "FAKE_BWS_FIXTURE": fixture, "FAKE_BWS_LOG": bws_log}
mock_vars = dict(BASE_VARS, argocd_bws_helper=FAKE, argocd_bws_python=sys.executable)
capture_bws = {"name": "capture argocd_bws", "no_log": True, "ansible.builtin.copy": {
    "content": "{{ argocd_bws | to_json }}", "dest": os.path.join(SCRATCH, "bws.json"), "mode": "0600"}}
write_fixture({"ARGOCD_K3S_BWS_PREFLIGHT": "canary-" + SENTINEL,
               "ARGOCD_K3S_ADMIN_PASSWORD_BCRYPT": "$2a$10$" + SENTINEL,
               "ARGOCD_K3S_ADMIN_PASSWORD_MTIME": "2026-11-27T00:00:00Z",
               "GIT_K3S_TOKEN": "tok-" + SENTINEL})
open(bws_log, "w").close()
repo_vars = {"argocd_repositories": [{"name": "repo-gitops", "url": "https://github.com/enuno/gitops.git",
                                      "username_bws_key": "GIT_K3S_TOKEN", "password_bws_key": "GIT_K3S_TOKEN"}]}
rc, out = run_play([role_tasks("secrets-read.yml"), capture_bws], dict(mock_vars, **repo_vars), mock_env, name="read-ok")
check("mock read succeeds", rc == 0, out[-1500:])
check("no secret value in -vvv output (read)", SENTINEL not in out)
calls = [json.loads(line) for line in open(bws_log) if line.strip()]
check("helper argv carries no values", calls and all(len(c["argv"]) == 1 and SENTINEL not in json.dumps(c["argv"])
                                                      for c in calls), calls)
bws = json.load(open(os.path.join(SCRATCH, "bws.json"))) if rc == 0 else {}
check("bcrypt hash resolved", bws.get("values", {}).get("admin_password_bcrypt", "").endswith(SENTINEL))
check("pre-flight value discarded (not fetched)", "preflight" not in bws.get("values", {}))
check("repo credential resolved by key", bws.get("values", {}).get("repo-pass:repo-gitops", "").endswith(SENTINEL))
check("oauth not fetched when operator install is off", "tailscale_oauth_client_secret" not in bws.get("values", {}))

write_fixture({"ARGOCD_K3S_ADMIN_PASSWORD_BCRYPT": "x"})
rc, out = run_play([role_tasks("secrets-read.yml")], mock_vars, mock_env, verbose="", name="read-nopre")
check("missing pre-flight key aborts", rc != 0 and "Bitwarden pre-flight failed" in out
      and "ARGOCD_K3S_BWS_PREFLIGHT" in out, out[-800:])
rc, out = run_play([role_tasks("secrets-read.yml")], mock_vars, dict(mock_env, FAKE_BWS_FAIL="1"), verbose="",
                   name="read-fail")
check("access failure aborts with a value-free reason", rc != 0 and "simulated access failure" in out, out[-800:])
rc, out = run_play([role_tasks("secrets-read.yml")], mock_vars, {"BWS_ACCESS_TOKEN": ""}, verbose="",
                   name="read-notoken")
check("missing BWS_ACCESS_TOKEN aborts", rc != 0 and "BWS_ACCESS_TOKEN" in out, out[-600:])
write_fixture({"ARGOCD_K3S_BWS_PREFLIGHT": "c"})
rc, out = run_play([role_tasks("secrets-read.yml")], dict(mock_vars, argocd_tailscale_operator_install=True),
                   mock_env, verbose="", name="read-oauth")
check("operator install requires the OAuth keys", rc != 0 and "TAILSCALE_K3S_OPERATOR_OAUTH_CLIENT_ID" in out, out[-800:])

# ---------------------------------------------------------------------------
print("\n== Secret objects built from mocked Bitwarden values (real expressions) ==")
fake_bws = {"present": {"admin_password_bcrypt": True, "admin_password_mtime": True, "server_secretkey": False,
                        "oidc_client_secret": True},
            "values": {"admin_password_bcrypt": "$2a$10$" + SENTINEL, "admin_password_mtime": "2026-11-27T00:00:00Z",
                       "oidc_client_secret": "oidc-" + SENTINEL, "repo-pass:repo-gitops": "pw-" + SENTINEL,
                       "notif:slack-token": "slack-" + SENTINEL}}
deliver = os.path.join(TASKS, "secrets-deliver.yml")


def as_capture(task, dest):
    """Turn a kubernetes.core.k8s task into a copy of its rendered definition."""
    t = copy.deepcopy(task)
    definition = t.pop("kubernetes.core.k8s")["definition"]
    t["vars"] = {"argocd_test_def": definition}
    t["ansible.builtin.copy"] = {"content": "{{ argocd_test_def | to_json }}", "dest": dest, "mode": "0600"}
    return t


tasks = [task_by_name(deliver, "Require the admin hash and its mtime together, or neither"),
         task_by_name(deliver, "Build argocd-secret data from Bitwarden (no dict-key templating)"),
         as_capture(task_by_name(deliver, "Deliver argocd-secret"), os.path.join(SCRATCH, "argocd-secret.json")),
         as_capture(task_by_name(deliver, "Deliver Git repository credential Secrets"),
                    os.path.join(SCRATCH, "repo-{{ item.name }}.json")),
         as_capture(task_by_name(deliver, "Deliver argocd-notifications-secret"),
                    os.path.join(SCRATCH, "notif.json"))]
rc, out = run_play(tasks, dict(HARNESS_VARS, argocd_bws=fake_bws, argocd_oidc_enabled=True,
                               argocd_oidc_secret_key="oidc.argocd.clientSecret",
                               argocd_notifications_secret_items={"slack-token": "ARGOCD_K3S_SLACK_TOKEN"},
                               argocd_repositories=[{"name": "repo-gitops", "url": "https://github.com/enuno/gitops.git",
                                                     "password_bws_key": "GIT_K3S_TOKEN"}]), name="deliver")
check("secret definitions render", rc == 0, out[-1500:])
check("no secret value in -vvv output (deliver)", SENTINEL not in out)
if rc == 0:
    sec = json.load(open(os.path.join(SCRATCH, "argocd-secret.json")))
    dec = {k: base64.b64decode(v).decode() for k, v in sec["data"].items()}
    check("argocd-secret carries admin.password + mtime", dec.get("admin.password", "").endswith(SENTINEL)
          and dec.get("admin.passwordMtime") == "2026-11-27T00:00:00Z")
    check("argocd-secret carries OIDC key", dec.get("oidc.argocd.clientSecret", "").endswith(SENTINEL))
    check("argocd-secret omits absent server.secretkey (Argo CD keeps its own)", "server.secretkey" not in dec)
    check("argocd-secret labelled part-of argocd", sec["metadata"]["labels"]["app.kubernetes.io/part-of"] == "argocd")
    repo = json.load(open(os.path.join(SCRATCH, "repo-repo-gitops.json")))
    check("repo Secret labelled secret-type repository",
          repo["metadata"]["labels"]["argocd.argoproj.io/secret-type"] == "repository")
    rdec = {k: base64.b64decode(v).decode() for k, v in repo["data"].items()}
    check("repo Secret has url/type/password, no username", rdec.get("url", "").endswith("gitops.git")
          and rdec.get("type") == "git" and rdec.get("password", "").endswith(SENTINEL) and "username" not in rdec)
    notif = json.load(open(os.path.join(SCRATCH, "notif.json")))
    check("notifications Secret maps k8s key to Bitwarden value",
          base64.b64decode(notif["data"]["slack-token"]).decode().endswith(SENTINEL))
bad = dict(fake_bws, present=dict(fake_bws["present"], admin_password_mtime=False))
rc, out = run_play(tasks[:1], dict(HARNESS_VARS, argocd_bws=bad), name="deliver-half")
check("hash without mtime is refused with a readable message", rc != 0 and "must both exist" in out, out[-600:])
check("refusal output carries no secret value", SENTINEL not in out)
nonbcrypt = dict(fake_bws, values=dict(fake_bws["values"], admin_password_bcrypt="plain-" + SENTINEL))
rc, out = run_play(tasks[:1], dict(HARNESS_VARS, argocd_bws=nonbcrypt), name="deliver-nonbcrypt")
check("non-bcrypt hash refused without echoing it", rc != 0 and "must both exist" in out and SENTINEL not in out,
      out[-600:])

# ---------------------------------------------------------------------------
print("\n== Bitwarden write path against the MOCK helper ==")
writeback = os.path.join(TASKS, "secrets-writeback.yml")
upsert = task_by_name(writeback, "Write the admin credential to Bitwarden (EXTERNAL WRITE)")
check_fail = task_by_name(writeback, "Fail when the Bitwarden write failed")
b64 = lambda s: base64.b64encode(s.encode()).decode()  # noqa: E731
wb_vars = dict(HARNESS_VARS, **mock_vars)
wb_vars.update(argocd_bws_write_enabled=True, argocd_initial_admin_present=True,
               argocd_live_hash_present=True, argocd_bws_organization_id="",
               argocd_initial_admin={"resources": [{"data": {"password": b64("plain-" + SENTINEL)}}]},
               argocd_secret_live={"resources": [{"data": {"admin.password": b64("$2a$10$" + SENTINEL),
                                                           "admin.passwordMtime": b64("2026-11-27T00:00:00Z")}}]},
               argocd_bws_write_note="test")
write_fixture({"ARGOCD_K3S_BWS_PREFLIGHT": "c"})
open(bws_log, "w").close()
rc1, out1 = run_play([upsert, check_fail], wb_vars, mock_env, name="wb1")
rc2, out2 = run_play([upsert, check_fail], wb_vars, mock_env, name="wb2")
store = json.load(open(fixture))
calls = [json.loads(line) for line in open(bws_log) if line.strip()]
check("first write reports changed", rc1 == 0 and "changed=1" in out1, out1[-800:])
check("second write is idempotent (changed=0)", rc2 == 0 and "changed=0" in out2, out2[-800:])
check("no secret value in -vvv output (write)", SENTINEL not in out1 + out2)
check("values reached the store via stdin", store.get("ARGOCD_K3S_ADMIN_PASSWORD") == "plain-" + SENTINEL
      and store.get("ARGOCD_K3S_ADMIN_PASSWORD_BCRYPT", "").endswith(SENTINEL))
check("write argv carries no values", calls and all(SENTINEL not in json.dumps(c["argv"]) for c in calls))
check("write targets exactly the three admin keys", calls and calls[0].get("item_keys") ==
      ["ARGOCD_K3S_ADMIN_PASSWORD", "ARGOCD_K3S_ADMIN_PASSWORD_BCRYPT", "ARGOCD_K3S_ADMIN_PASSWORD_MTIME"])
rc, out = run_play([upsert, check_fail], dict(wb_vars, argocd_bws_write_enabled=False), mock_env, verbose="",
                   name="wb-off")
check("write disabled sends nothing", rc == 0 and "skipping" in out.lower())

closed = task_by_name(writeback, "Fail closed when escrow was enabled but could not run")
rc, out = run_play([upsert, closed], dict(wb_vars, argocd_live_hash_present=False), mock_env, verbose="",
                   name="wb-nohash")
check("escrow enabled but hash not yet written fails closed", rc != 0 and "re-run once it is Ready" in out, out[-600:])
check("no secret value in output (escrow not ready)", SENTINEL not in out)

print("\n== initial-secret cleanup gate (MOCK helper) ==")
wb_doc = load(writeback)
escrow_block = [t_ for t_ in wb_doc if t_.get("name") == "Escrow the generated admin credential"][0]
cleanup_block = [t_ for t_ in wb_doc if t_.get("name", "").startswith("Delete argocd-initial-admin-secret after")][0]
check("delete is outside the escrow-needed block",
      not any("state" in (x.get("kubernetes.core.k8s") or {}) for x in walk_tasks(escrow_block["block"]))
      and "argocd_escrow_needed | bool" not in yaml.safe_dump(cleanup_block))
check("cleanup gated only by its own switch and check mode",
      cleanup_block["when"] == ["argocd_delete_initial_admin_secret | bool", "not ansible_check_mode"])
reread = task_by_name(writeback, "Re-read the escrowed admin credential from Bitwarden")
compare = task_by_name(writeback, "Compare the escrowed password with the initial secret (boolean only)")
refuse = task_by_name(writeback, "Refuse deletion unless Bitwarden holds the same password")
cleanup_vars = dict(wb_vars, argocd_cleanup_initial={"resources": [{"data": {"password": b64("plain-" + SENTINEL)}}]})
full = {"ARGOCD_K3S_ADMIN_PASSWORD": "plain-" + SENTINEL, "ARGOCD_K3S_ADMIN_PASSWORD_BCRYPT": "$2a$10$h",
        "ARGOCD_K3S_ADMIN_PASSWORD_MTIME": "2026-11-27T00:00:00Z"}
for label, store_data, ok in [
        ("earlier escrow verifies and allows delete", full, True),
        ("mismatched escrow refuses delete", dict(full, ARGOCD_K3S_ADMIN_PASSWORD="other-" + SENTINEL), False),
        ("missing mtime refuses delete", {k: v for k, v in full.items() if not k.endswith("MTIME")}, False)]:
    write_fixture(store_data)
    rc, out = run_play([reread, compare, refuse], cleanup_vars, mock_env, name="cl-" + str(abs(hash(label)) % 10 ** 8))
    check(label, (rc == 0) if ok else (rc != 0 and "Refusing to delete" in out), out[-600:])
    check("no secret value in output (%s)" % label, SENTINEL not in out)

print("\n== operator install names its Deployment for the readiness wait ==")
helm_task = task_by_name(os.path.join(TASKS, "tailscale-operator.yml"), "Install the pinned tailscale-operator chart")
check("operator fullnameOverride == argocd_tailscale_operator_deployment",
      helm_task["kubernetes.core.helm"]["release_values"].get("fullnameOverride")
      == "{{ argocd_tailscale_operator_deployment }}")

# ---------------------------------------------------------------------------
print("\n== helper unit tests (fake SDK client, in-process) ==")
spec = importlib.util.spec_from_file_location("argocd_bws", HELPER)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
PROJECT = "72974d0e-81af-4678-bab7-b46000985859"
ORG = "93331de5-fa6e-44ab-8aee-b3840034e681"


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeSecrets:
    def __init__(self, records):
        self.records = records  # id -> dict(key, value, note, project)

    def list(self, org):
        data = [Obj(id=i, key=r["key"], organization_id=ORG, project_ids=[r["project"]])
                for i, r in self.records.items()]
        return Obj(success=True, data=Obj(data=data))

    def get(self, sid):
        r = self.records[sid]
        return Obj(success=True, data=Obj(id=sid, key=r["key"], value=r["value"], note=r["note"],
                                          project_id=r["project"]))

    def create(self, org, key, value, note, project_ids):
        sid = "%08d-0000-0000-0000-000000000000" % (len(self.records) + 1)
        self.records[sid] = {"key": key, "value": value, "note": note, "project": str(project_ids[0])}
        return self.get(sid)

    def update(self, org, sid, key, value, note, project_ids):
        self.records[sid].update(value=value)
        return self.get(sid)


class FakeClient:
    def __init__(self, records):
        self._s = FakeSecrets(records)

    def projects(self):
        return Obj(get=lambda pid: Obj(success=True, data=Obj(organization_id=ORG)))

    def secrets(self):
        return self._s


def real_sdk_signatures():
    """Signatures of the real bitwarden-sdk SecretsClient, read from an
    interpreter that has it (ARGOCD_TEST_BWS_PYTHON or the repo's known
    controller venv). None when no such interpreter exists."""
    candidates = [os.environ.get("ARGOCD_TEST_BWS_PYTHON", ""),
                  os.path.expanduser("~/.local/share/noesis-unifi-controller-venv/bin/python")]
    probe = ("import inspect, json, bitwarden_sdk.bitwarden_client as c\n"
             "print(json.dumps({n: [p for p in inspect.signature(getattr(c.SecretsClient, n)).parameters]"
             " for n in ('get', 'list', 'create', 'update')}))")
    for py in candidates:
        if py and os.path.exists(py):
            proc = subprocess.run([py, "-c", probe], capture_output=True, text=True)
            if proc.returncode == 0:
                return json.loads(proc.stdout)
    return None


real_sigs = real_sdk_signatures()
if real_sigs is None:
    skip("fake SDK signatures match bitwarden-sdk", "no interpreter with bitwarden-sdk found")
else:
    import inspect
    for name in ("get", "list", "create", "update"):
        fake = [p for p in inspect.signature(getattr(FakeSecrets, name)).parameters]
        check("fake SDK %s() has the real arity" % name, len(fake) == len(real_sigs[name]),
              "fake %s vs real %s" % (fake, real_sigs[name]))
    check("real update() is (organization_id, id, key, value, note, project_ids)",
          real_sigs["update"] == ["self", "organization_id", "id", "key", "value", "note", "project_ids"],
          real_sigs["update"])


def call(request, records):
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        rc = helper.main(stdin=io.StringIO(json.dumps(request)), client_factory=lambda: FakeClient(records))
    finally:
        sys.stdout, sys.stderr = old
    return rc, out.getvalue(), err.getvalue()


recs = {"a1": {"key": "K_ONE", "value": "v1-" + SENTINEL, "note": "", "project": PROJECT},
        "a2": {"key": "K_DUP", "value": "x", "note": "", "project": PROJECT},
        "a3": {"key": "K_DUP", "value": "y", "note": "", "project": PROJECT},
        "a4": {"key": "K_OTHER_PROJECT", "value": "z", "note": "", "project": ORG}}
rc, out, err = call({"op": "resolve", "project_id": PROJECT, "keys": {"one": "K_ONE", "none": "K_NONE"},
                     "fetch": ["one", "none"]}, dict(recs))
res = json.loads(out) if rc == 0 else {}
check("resolve: present/absent by key", rc == 0 and res["present"] == {"one": True, "none": False}, err)
check("resolve: fetch returns only present values", rc == 0 and list(res["values"]) == ["one"])
rc, out, err = call({"op": "resolve", "project_id": PROJECT, "keys": {"one": "K_ONE"}, "probe": ["one"]}, dict(recs))
check("resolve: probe reads but never returns the value", rc == 0 and SENTINEL not in out and json.loads(out)["values"] == {})
rc, out, err = call({"op": "resolve", "project_id": PROJECT, "keys": {"d": "K_DUP"}}, dict(recs))
check("resolve: duplicate key fails closed", rc == 2 and "ambiguous" in err and "x" not in err.split(":")[-1].strip().split(", "))
rc, out, err = call({"op": "resolve", "project_id": PROJECT, "keys": {"o": "K_OTHER_PROJECT"}, "require": ["o"]}, dict(recs))
check("resolve: other project's record does not count", rc == 2 and "missing" in err)
rc, out, err = call({"op": "resolve", "project_id": PROJECT, "organization_id": PROJECT, "keys": {}}, dict(recs))
check("resolve: organization mismatch fails", rc == 2 and "organization" in err)
store_recs = dict(recs)
rc, out, err = call({"op": "upsert", "project_id": PROJECT, "items": {"K_NEW": "n-" + SENTINEL}}, store_recs)
check("upsert: creates absent key", rc == 0 and json.loads(out)["results"]["K_NEW"]["action"] == "created"
      and SENTINEL not in out)
rc, out, err = call({"op": "upsert", "project_id": PROJECT, "items": {"K_NEW": "n-" + SENTINEL}}, store_recs)
check("upsert: identical value is unchanged", rc == 0 and json.loads(out)["changed"] is False)
rc, out, err = call({"op": "upsert", "project_id": PROJECT, "items": {"K_ONE": "changed"}}, store_recs)
check("upsert: different value is updated", rc == 0 and json.loads(out)["results"]["K_ONE"]["action"] == "updated")
rc, out, err = call({"op": "upsert", "project_id": PROJECT, "items": {"K_DUP": "q"}}, store_recs)
check("upsert: refuses ambiguous key", rc == 2 and "ambiguous" in err)


def boom():
    raise RuntimeError("https://user:" + SENTINEL + "@api.bitwarden.com")


out, err = io.StringIO(), io.StringIO()
old = sys.stdout, sys.stderr
sys.stdout, sys.stderr = out, err
try:
    rc = helper.main(stdin=io.StringIO(json.dumps({"op": "resolve", "project_id": PROJECT, "keys": {}})),
                     client_factory=boom)
finally:
    sys.stdout, sys.stderr = old
check("helper never echoes SDK exception text", rc == 1 and SENTINEL not in err.getvalue() + out.getvalue())

# ---------------------------------------------------------------------------
subprocess.run(["rm", "-rf", SCRATCH], check=False)
print("\npassed: %d  failed: %d  skipped: %d" % (passes, len(failures), len(skips)))
print("NOTE: Bitwarden is mocked; this does not prove real Bitwarden, Tailscale or cluster behaviour.")
if failures:
    sys.exit(1)
