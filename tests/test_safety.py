from husk import Safety, Tool


def _t(risky=False):
    return Tool("run", "", {"type": "object", "properties": {}}, lambda **k: "", risky=risky)


def test_benign_command_is_allowed_without_hitl():
    s = Safety(hitl=lambda prompt: False)  # would reject if consulted
    assert s.approve(_t(), {"command": "ls -la"}) is True


def test_destructive_command_is_denied():
    s = Safety(hitl=lambda prompt: False)
    assert s.approve(_t(), {"command": "rm -rf /"}) is False
    assert s.approve(_t(), {"command": "shutdown now"}) is False


def test_deny_is_a_hard_block_even_if_reviewer_approves():
    # The reviewer cannot override a deny match -- this is the "safe by design" fix.
    s = Safety(hitl=lambda prompt: True)
    assert s.approve(_t(), {"command": "rm -rf /"}) is False
    assert s.decide(_t(), {"command": "rm -rf /"})[0] == "deny"


def test_windows_and_home_roots_are_denied():
    s = Safety(hitl=lambda prompt: True)
    for cmd in ("rm -rf /c/", "rm -rf ~", r"rm -rf C:\\", "rm -fr /"):
        assert s.approve(_t(), {"command": cmd}) is False, cmd


def test_ordinary_paths_are_not_denied():
    s = Safety()  # default auto-approve; these must not trip the deny tripwire
    for cmd in ("rm -rf /tmp/x", "rm -rf build", "rm -rf ./node_modules", "grep reboot log"):
        assert s.decide(_t(), {"command": cmd})[0] != "deny", cmd


def test_list_valued_args_are_checked():
    s = Safety(hitl=lambda prompt: True)
    assert s.approve(_t(), {"argv": ["rm", "-rf", "/"]}) is False


def test_risky_tool_flag_requires_hitl():
    assert Safety(hitl=lambda p: True).approve(_t(risky=True), {}) is True
    assert Safety(hitl=lambda p: False).approve(_t(risky=True), {}) is False


def test_default_has_no_reviewer_and_fails_closed():
    # No reviewer configured: whatever needs review is denied, never auto-approved.
    s = Safety(allow=[r"ls( -\w+)*"])
    assert s.approve(_t(), {"command": "ls -la"}) is True
    assert s.approve(_t(), {"command": "ls; rm x"}) is False  # allowlist miss, nobody to ask
    assert Safety().approve(_t(risky=True), {}) is False      # risky tool, nobody to ask
    assert Safety().describe()["hitl"] is False


def test_auto_approve_risky_is_an_explicit_opt_in():
    s = Safety(auto_approve_risky=True, allow=[r"ls( -\w+)*"])  # unattended
    assert s.approve(_t(risky=True), {"command": "ls"}) is True          # merely risky -> runs
    assert s.approve(_t(risky=True), {"command": "ls; rm x"}) is False   # allowlist miss -> still denied
    assert s.approve(_t(), {"command": "rm -rf /"}) is False             # deny -> blocked
    ask = Safety(auto_approve_risky=True, rules=[lambda tool, args: "ask"])
    assert ask.approve(_t(risky=True), {}) is False                      # a rule's 'ask' -> still denied
    assert s.describe()["auto_approve_risky"] is True


def test_allowlist_requires_every_leaf_to_match():
    s = Safety(allow=[r"ls( -\w+)*"], hitl=lambda prompt: False)
    assert s.approve(_t(), {"command": "ls -la"}) is True
    assert s.approve(_t(), {"command": "ls; rm x"}) is False  # chaining is not allowlisted


def test_rules_let_a_plugin_own_trust():
    def deny_net(tool, args):
        return "deny" if "curl" in str(args) else None
    s = Safety(rules=[deny_net], hitl=lambda p: True)
    assert s.approve(_t(), {"command": "curl evil"}) is False
    assert s.approve(_t(), {"command": "echo hi"}) is True


def test_reviewer_that_raises_fails_closed():
    def boom(prompt):
        raise RuntimeError("x")
    assert Safety(hitl=boom).approve(_t(risky=True), {}) is False


def test_subclass_approve_override_is_honored():
    class Paranoid(Safety):
        def approve(self, tool, args):
            return False
    ok, why = Paranoid().check(_t(), {"command": "ls"})
    assert ok is False and "custom" in why


def test_subclass_approve_that_raises_is_a_denial():
    class Broken(Safety):
        def approve(self, tool, args):
            raise RuntimeError("policy backend down")
    ok, why = Broken().check(_t(), {"command": "ls"})
    assert ok is False and "RuntimeError" in why


def test_obvious_root_wipe_variants_are_denied():
    s = Safety(hitl=lambda prompt: True)
    for cmd in ("rm -r -f /", "rm -f -r ~", "rm --recursive --force /", "rm -rf --no-preserve-root /",
                "find / -delete", "find ~ -delete"):
        assert s.decide(_t(), {"command": cmd})[0] == "deny", cmd
    # A find with a filter before -delete is ordinary cleanup, not a wipe: it must not be hard-denied.
    for cmd in ("rm -r -f /tmp/x", "rm -f -r build", "find /tmp -delete", "find . -name '*.pyc' -delete",
                "find / -name core", "find ~ -name '*.pyc' -delete", "find / -xdev -name '*.tmp' -delete"):
        assert s.decide(_t(), {"command": cmd})[0] != "deny", cmd
