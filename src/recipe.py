# The recipe's entry point. scripts/build-recipe puts src/sandbox.py in front of this file.


def recipe_name():
    slug = re.sub(r"[^a-z0-9]+", "-", os.environ.get("ORCA_WORKSPACE_NAME", "").lower()).strip("-")[:40].strip("-")
    unique = re.sub(r"[^a-z0-9]", "", os.environ.get("ORCA_VM_INSTANCE_ID", "").lower())[-8:] or str(int(time.time()))
    return f"{slug or 'workspace'}-{unique}"


def recipe_create():
    if os.environ.get("ORCA_RECIPE_RESULT_SCHEMA_VERSION") != "2":
        sys.exit("this recipe needs Orca 1.4.246 or later")
    c = config()
    box = Box(recipe_name())
    done = False
    try:
        box.create(c)
        root = box.send_repo(os.environ.get("ORCA_REPO_PATH") or os.getcwd(), os.environ["ORCA_REPO_REF_HEAD"],
                             os.environ["ORCA_REPO_BRANCH"])
        box.claude_login(c["claudeLogin"])
        box.known_hosts(add=True)
        if c["claudeLogin"] == "host":
            box.start_keeper([sys.executable, "-c", os.environ["SANDBOX_SOURCE"], "keep", box.name])
        done = True
    finally:
        if not done and box.st:
            log("create failed, deleting the sandbox")
            box.remove(c)
    print(json.dumps({"schemaVersion": 2, "checkoutMode": "provisioned-root", "connection": {
        "type": "ssh", "projectRoot": root, "target": {
            "label": f"Dokploy sandbox {box.name}", "host": box.host, "port": 22, "username": "node",
            "identityFile": os.path.join(box.dir, "id"), "identitiesOnly": True, "proxyCommand": box.proxy()}},
        "userData": {"name": box.name, "sandboxId": box.st["sandboxId"], "serverId": box.st["serverId"]}}))


def recipe_destroy():
    """Orca passes the result of create on stdin. Works when the sandbox, or our notes about it, are already gone."""
    data = (json.load(sys.stdin).get("recipeResult") or {}).get("userData") or {}
    if not data.get("name"):
        sys.exit("Orca passed no sandbox name")
    box = Box(data["name"])
    if os.path.exists(box.file):
        box.load()
    else:
        box.st = {k: data.get(k) for k in ("sandboxId", "serverId")}
    box.remove(config())
    log("sandbox deleted")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))  # so that create cleans up when it is cancelled
    if sys.argv[1] == "keep":
        Box(sys.argv[2]).keep()
    else:
        {"create": recipe_create, "destroy": recipe_destroy}[sys.argv[1]]()
