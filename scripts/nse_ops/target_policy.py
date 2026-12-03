"""Bounded project/exact-secret inspection; never traverse organization IAM."""

from __future__ import annotations

from .controller import PROFILE, PROJECT, digest, require, secret_mount_roles

SECRET_ACCESS = "secretmanager.versions.access"
EXACT = {
    "members": ["serviceAccount:tl-dev-runtime@trillionlane-dev.iam.gserviceaccount.com"],
    "role": "roles/secretmanager.secretAccessor",
    "condition": {
        "title": "ExcludeOnlyMFDataNSECredentialSecrets",
        "description": "Preserve other Secret Accessor reads; exclude both exact global NSE credential secrets and all their versions/aliases.",
        "expression": "resource.name != 'projects/135678656281/secrets/mfdata-nse-owner-dsn-dev' && !resource.name.startsWith('projects/135678656281/secrets/mfdata-nse-owner-dsn-dev/versions/') && resource.name != 'projects/135678656281/secrets/mfdata-nse-ingest-dsn-dev' && !resource.name.startsWith('projects/135678656281/secrets/mfdata-nse-ingest-dsn-dev/versions/')",
    },
}
HUMANS = {"user:trillionlaneassetmanagement@gmail.com", "user:admin@trillionlane.in"}


def permissions(cloud, role):
    if role.startswith("roles/"):
        args = ("iam", "roles", "describe", role)
    else:
        pieces = role.split("/")
        require(
            len(pieces) == 4 and pieces[:3] == ["projects", PROJECT, "roles"],
            "NSE_ROLE_DEFINITION_OUTSIDE_TARGET_SCOPE",
        )
        args = ("iam", "roles", "describe", pieces[3], "--project=" + PROJECT)
    value = cloud.command(*args, "--format=json", json_output=True)
    require(isinstance(value.get("includedPermissions"), list), "NSE_ROLE_PERMISSIONS_UNVERIFIED")
    return set(value["includedPermissions"])


def access(cloud, bindings, *, project_scope):
    members = []
    exclusions = []
    roles = {}
    for binding in bindings:
        role = binding["role"]
        if role not in roles:
            roles[role] = permissions(cloud, role)
        if SECRET_ACCESS not in roles[role]:
            continue
        if binding.get("condition"):
            require(
                project_scope and binding == EXACT and not exclusions,
                "NSE_CONDITIONAL_SECRET_ACCESS_UNRESOLVED",
            )
            exclusions.append(binding)
        else:
            require(isinstance(binding.get("members"), list), "NSE_ACCESSOR_MEMBERS_INVALID")
            members.extend(binding["members"])
    return {
        "members": sorted(set(members)),
        "reviewed_target_exclusions": exclusions,
        "payload_bindings": [b for b in bindings if SECRET_ACCESS in roles[b["role"]]],
    }


def verify(cloud, action, *, after=False, reuse_bootstrap_credentials=False):
    require(not reuse_bootstrap_credentials or action == "bootstrap", "NSE_RECOVERY_ACTION_DIFFERS")
    project = cloud.command("projects", "describe", PROJECT, "--format=json", json_output=True)
    require(
        str(project.get("projectNumber")) == PROFILE["project_number"], "NSE_PROJECT_NUMBER_DIFFERS"
    )
    policy = cloud.command("projects", "get-iam-policy", PROJECT, "--format=json", json_output=True)
    projected = access(cloud, policy.get("bindings", []), project_scope=True)
    require(
        projected["reviewed_target_exclusions"] == [EXACT],
        "NSE_REQUIRED_SECRET_EXCLUSION_MISSING",
    )
    require(set(projected["members"]) <= HUMANS, "NSE_PROJECT_SECRET_ACCESS_UNSAFE")
    existing = {}
    for name in ("tlws-mf-data-admin-dsn-dev", "tlws-mf-review-read-dsn-dev"):
        local = cloud.command(
            "secrets",
            "get-iam-policy",
            name,
            "--project=" + PROJECT,
            "--format=json",
            json_output=True,
        )
        existing[name] = access(cloud, local.get("bindings", []), project_scope=False)
        versions = cloud.command(
            "secrets",
            "versions",
            "list",
            name,
            "--project=" + PROJECT,
            "--format=json",
            json_output=True,
        )
        require(
            any(
                v["name"].endswith("/versions/1") and v.get("state") == "ENABLED" for v in versions
            ),
            "NSE_EXISTING_SECRET_VERSION_UNAVAILABLE",
        )
    secrets = {
        x["name"].split("/")[-1]: x
        for x in cloud.command(
            "secrets", "list", "--project=" + PROJECT, "--format=json", json_output=True
        )
    }
    targets = {PROFILE["secret_ids"][role]: role for role in ("owner", "writer")}
    if action == "bootstrap" and not after and not reuse_bootstrap_credentials:
        require(not secrets.keys() & targets.keys(), "NSE_BOOTSTRAP_TARGET_SECRET_ALREADY_EXISTS")
    else:
        require(targets.keys() <= secrets.keys(), "NSE_TARGET_SECRET_MISSING")
    for name in sorted(targets.keys() & secrets.keys()):
        value = cloud.command(
            "secrets",
            "get-iam-policy",
            name,
            "--project=" + PROJECT,
            "--format=json",
            json_output=True,
        )
        local = access(cloud, value.get("bindings", []), project_scope=False)
        role = targets[name]
        expected = set()
        if reuse_bootstrap_credentials or action != "bootstrap":
            runtime = "bootstrap" if reuse_bootstrap_credentials or role == "owner" else "publish"
            expected.add("serviceAccount:" + PROFILE["runtime_accounts"][runtime])
        require(set(local["members"]) == expected, "NSE_EXACT_SECRET_ACCESS_DIFFERS")
        versions = cloud.command(
            "secrets",
            "versions",
            "list",
            name,
            "--project=" + PROJECT,
            "--format=json",
            json_output=True,
        )
        require(
            len(versions) == 1
            and versions[0]["name"].endswith("/versions/1")
            and versions[0].get("state") == "ENABLED",
            "NSE_TARGET_VERSION_DIFFERS",
        )
        if reuse_bootstrap_credentials:
            pinned = PROFILE["bootstrap_recovery"][role]
            resource = f"projects/{PROFILE['project_number']}/secrets/{name}"
            require(
                secrets[name]["name"] == resource
                and secrets[name].get("createTime") == pinned["secret_created_at"]
                and versions[0]["name"] == resource + "/versions/1"
                and versions[0].get("createTime") == pinned["version_created_at"],
                "NSE_RECOVERY_SECRET_PROVENANCE_DIFFERS",
            )
    return {
        "scope": "TARGET_PROJECT_AND_EXACT_SECRET_RESOURCES",
        "organization_inheritance": "NOT_ASSESSED_OUT_OF_SCOPE",
        "project_access": projected,
        "project_policy_sha256": digest(policy),
        "existing_secret_access": existing,
    }


def runtime_prerequisites(cloud, action, *, reuse_bootstrap_credentials=False):
    """Prove explicit target grants; do not borrow the controller's privileges.

    This is bounded binding evidence, not an organization effective-access audit.
    Conditional grants that this operation cannot interpret are not counted.
    """
    account = PROFILE["runtime_accounts"][action]
    member = "serviceAccount:" + account
    metadata = cloud.command(
        "iam",
        "service-accounts",
        "describe",
        account,
        "--project=" + PROJECT,
        "--format=json",
        json_output=True,
    )
    require(
        metadata.get("email") == account and not metadata.get("disabled"),
        "NSE_RUNTIME_IDENTITY_UNAVAILABLE",
    )
    policy = cloud.command("projects", "get-iam-policy", PROJECT, "--format=json", json_output=True)
    caps = set()
    for binding in policy.get("bindings", []):
        if member in binding.get("members", []) and not binding.get("condition"):
            caps |= permissions(cloud, binding["role"])
    required = {"cloudsql.instances.connect", "cloudsql.instances.get"}
    if action == "bootstrap" and not reuse_bootstrap_credentials:
        required |= {"secretmanager.secrets.create", "secretmanager.versions.add"}
    require(required <= caps, "NSE_RUNTIME_PROJECT_CAPABILITIES_UNVERIFIED")
    for role in secret_mount_roles(action, reuse_bootstrap_credentials):
        name = PROFILE["secret_ids"][role]
        value = cloud.command(
            "secrets",
            "get-iam-policy",
            name,
            "--project=" + PROJECT,
            "--format=json",
            json_output=True,
        )
        resolved = access(cloud, value.get("bindings", []), project_scope=False)
        require(member in resolved["members"], "NSE_RUNTIME_MOUNT_ACCESS_UNVERIFIED")
    return {
        "runtime": account,
        "evidence_scope": "TARGET_PROJECT_AND_EXACT_SECRET_RESOURCES",
        "required_project_permissions": sorted(required),
        "mounted_versions": "EXACT_VERSION_1",
    }
