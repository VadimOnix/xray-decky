"""Tests for backend.src.net_env (Decky sandbox network-environment repair)."""

import ssl
from unittest.mock import patch

from backend.src import net_env


# --- clean_subprocess_env ---


def test_clean_env_drops_every_sandbox_variable():
    dirty = {
        "PATH": "/usr/bin",
        "LD_LIBRARY_PATH": "/tmp/_MEIabc",
        "LD_PRELOAD": "/tmp/_MEIabc/libz.so",
        "SSL_CERT_FILE": "/tmp/_MEIabc/certifi/cacert.pem",
        "SSL_CERT_DIR": "/tmp/_MEIabc/certs",
        "CURL_CA_BUNDLE": "/tmp/_MEIabc/certifi/cacert.pem",
        "REQUESTS_CA_BUNDLE": "/tmp/_MEIabc/certifi/cacert.pem",
        "OPENSSL_CONF": "/tmp/_MEIabc/openssl.cnf",
    }
    cleaned = net_env.clean_subprocess_env(dirty)
    assert cleaned == {"PATH": "/usr/bin"}
    # The caller's mapping is never mutated.
    assert "LD_LIBRARY_PATH" in dirty


def test_clean_env_is_a_noop_on_an_already_clean_environment():
    clean = {"PATH": "/usr/bin", "HOME": "/root"}
    assert net_env.clean_subprocess_env(clean) == clean


def test_clean_env_defaults_to_the_process_environment():
    with patch.dict("os.environ", {"LD_PRELOAD": "/tmp/_MEIabc/x.so"}, clear=False):
        assert "LD_PRELOAD" not in net_env.clean_subprocess_env()


# --- system_ca_bundle ---


def test_system_ca_bundle_picks_the_first_existing_candidate():
    net_env.system_ca_bundle.cache_clear()
    present = net_env.CA_BUNDLE_CANDIDATES[-1]
    with patch("os.path.isfile", lambda p: p == present):
        assert net_env.system_ca_bundle() == present
    net_env.system_ca_bundle.cache_clear()


def test_system_ca_bundle_is_none_when_no_candidate_exists():
    net_env.system_ca_bundle.cache_clear()
    with patch("os.path.isfile", lambda _p: False):
        assert net_env.system_ca_bundle() is None
    net_env.system_ca_bundle.cache_clear()


# --- client_ssl_context ---


def test_client_ssl_context_pins_the_system_bundle():
    """
    The context must not be left to read SSL_CERT_FILE/SSL_CERT_DIR, which the
    sandbox may point at a path that verifies nothing.
    """
    loaded = []

    class _Ctx:
        def load_verify_locations(self, cafile=None, **_kw):
            loaded.append(cafile)

    net_env.client_ssl_context.cache_clear()
    try:
        with patch.object(net_env, "system_ca_bundle", lambda: "/etc/ssl/ca.pem"):
            with patch("ssl.create_default_context", lambda: _Ctx()):
                ctx = net_env.client_ssl_context()
    finally:
        net_env.client_ssl_context.cache_clear()

    assert ctx is not None
    assert loaded == ["/etc/ssl/ca.pem"]


def test_client_ssl_context_falls_back_to_default_when_no_bundle_found():
    net_env.client_ssl_context.cache_clear()
    try:
        with patch.object(net_env, "system_ca_bundle", lambda: None):
            ctx = net_env.client_ssl_context()
    finally:
        net_env.client_ssl_context.cache_clear()
    # Still a usable context — never None, or callers would silently downgrade.
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED


def test_client_ssl_context_survives_an_unreadable_bundle():
    def _boom(cafile=None, **_kw):
        raise OSError("unreadable")

    class _Ctx:
        verify_mode = ssl.CERT_REQUIRED
        load_verify_locations = staticmethod(_boom)

    net_env.client_ssl_context.cache_clear()
    try:
        with patch.object(net_env, "system_ca_bundle", lambda: "/etc/ssl/ca.pem"):
            with patch("ssl.create_default_context", lambda: _Ctx()):
                assert net_env.client_ssl_context() is not None
    finally:
        net_env.client_ssl_context.cache_clear()


def test_client_ssl_context_is_cached():
    net_env.client_ssl_context.cache_clear()
    try:
        first = net_env.client_ssl_context()
        second = net_env.client_ssl_context()
        assert first is second
    finally:
        net_env.client_ssl_context.cache_clear()


# --- shared firewall/routing constants & helpers ---


def test_shared_network_constants():
    assert net_env.PROXY_FWMARK == 0x5852
    assert net_env.PROXY_FWMARK_HEX == "0x5852"
    assert net_env.TUN_INTERFACE == "xray0"
    assert net_env.TUN_DNS_TARGET == "1.1.1.1"
    # CGNAT 100.64.0.0/10 must be DNATed for DNS, NEVER permitted in LAN kill switch!
    assert "100.64.0.0/10" in net_env.PRIVATE_DNS_IPV4_CIDRS
    assert "100.64.0.0/10" not in net_env.LAN_IPV4_CIDRS
    assert "224.0.0.0/4" in net_env.LAN_IPV4_CIDRS
    assert "255.255.255.255/32" in net_env.LAN_IPV4_CIDRS
    assert "ff02::/16" in net_env.LAN_IPV6_CIDRS


def test_is_ip_literal():
    assert net_env.is_ip_literal("1.2.3.4") is True
    assert net_env.is_ip_literal("2001:db8::1") is True
    assert net_env.is_ip_literal("[2001:db8::1]") is True
    assert net_env.is_ip_literal("vpn.example.com") is False
    assert net_env.is_ip_literal("fe80::1%wlan0") is False
    assert net_env.is_ip_literal("") is False
    assert net_env.is_ip_literal(None) is False


def test_system_bootstrap_dns_prefers_systemd_resolve_filters_loopback_and_orders_v4_first(
    tmp_path,
):
    systemd_conf = tmp_path / "systemd-resolv.conf"
    etc_conf = tmp_path / "etc-resolv.conf"

    systemd_conf.write_text(
        "# generated\n"
        "nameserver 127.0.0.53\n"
        "nameserver ::1\n"
        "nameserver 0.0.0.0\n"
        "nameserver fe80::1%wlan0\n"
        "nameserver 2001:4860:4860::8888\n"
        "nameserver 192.168.1.1\n"
        "nameserver 192.168.1.1\n"
        "nameserver 9.9.9.9\n"
        "nameserver not-an-ip\n"
    )
    etc_conf.write_text("nameserver 8.8.4.4\n")

    # Prefers first usable file, orders IPv4 ahead of IPv6, deduplicates.
    assert net_env.system_bootstrap_dns([str(systemd_conf), str(etc_conf)]) == [
        "192.168.1.1",
        "9.9.9.9",
        "2001:4860:4860::8888",
    ]

    # Falls back to second file when first has only loopback.
    systemd_conf.write_text("nameserver 127.0.0.53\n")
    assert net_env.system_bootstrap_dns([str(systemd_conf), str(etc_conf)]) == [
        "8.8.4.4"
    ]

    # Falls back to public defaults when no usable nameserver exists.
    etc_conf.write_text("nameserver 127.0.0.53\n")
    assert net_env.system_bootstrap_dns([str(systemd_conf), str(etc_conf)]) == [
        "1.1.1.1",
        "8.8.8.8",
    ]


def test_is_iptables_unavailable_handles_legacy_and_nft():
    assert net_env.is_iptables_unavailable(127, "ip6tables not found") is True
    assert net_env.is_iptables_unavailable(3, "modprobe failed") is True
    assert net_env.is_iptables_unavailable(
        1, "ip6tables v1.8.10 (nf_tables): Table does not exist (do you need to insmod?)"
    ) is True
    assert net_env.is_iptables_unavailable(
        1, "ip6tables: Address family not supported by protocol"
    ) is True
    assert net_env.is_iptables_unavailable(
        1, "iptables: can't initialize iptables table `nat'"
    ) is True
    # Missing custom chain (-F/-C on nonexistent chain) must NEVER be misread
    # as an unavailable table/family!
    assert net_env.is_iptables_unavailable(
        1, "iptables: No chain/target/match by that name."
    ) is False
    assert net_env.is_iptables_unavailable(
        1, "ip6tables: No chain/target/match by that name."
    ) is False
    assert net_env.is_iptables_unavailable(
        1, "ip6tables v1.8.10: Couldn't load match `mark': unknown extension"
    ) is False
    assert net_env.is_iptables_unavailable(0, "") is False
    assert net_env.is_iptables_unavailable(1, "Permission denied") is False


def test_run_iptables_cleans_env_prepends_lock_wait_and_reaps_timeout(monkeypatch):
    import asyncio

    captured = {}

    class _OkProc:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*args, **kwargs):
        captured["args"] = list(args)
        captured["env"] = kwargs.get("env")
        return _OkProc()

    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    rc, err = asyncio.run(net_env.run_iptables("iptables", ["-L", "OUTPUT"]))
    assert rc == 0 and err == ""
    assert captured["args"] == ["iptables", "-w", "5", "-L", "OUTPUT"]
    assert "LD_LIBRARY_PATH" not in captured["env"]

    # FileNotFoundError -> rc 127
    async def missing_exec(*_args, **_kwargs):
        raise FileNotFoundError("no binary")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing_exec)
    rc_missing, _ = asyncio.run(net_env.run_iptables("ip6tables", ["-L"]))
    assert rc_missing == 127

    # Timeout -> kill + wait
    class _HungProc:
        returncode = None
        killed = False
        waited = False

        async def communicate(self):
            await asyncio.sleep(10)
            return b"", b""

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            self.waited = True
            return self.returncode

    hung = _HungProc()

    async def hung_exec(*_args, **_kwargs):
        return hung

    monkeypatch.setattr(asyncio, "create_subprocess_exec", hung_exec)
    rc_to, err_to = asyncio.run(
        net_env.run_iptables("iptables", ["-L"], timeout=0.05)
    )
    assert rc_to != 0
    assert hung.killed is True
    assert hung.waited is True
    assert "timed out" in err_to.lower()

