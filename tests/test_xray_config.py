"""Tests for XrayManager._build_xray_config (xray-core config generation)."""

import pytest

from backend.src.xray_manager import XrayManager


UUID = "a5a075d3-b3d5-4a03-b2e0-8a1f04b1cf75"


def _build(profile, tun_mode=False, outbound_interface=None):
    return XrayManager()._build_xray_config(profile, tun_mode, outbound_interface)


def _proxy_outbound(config):
    return next(o for o in config["outbounds"] if o.get("tag") == "proxy")


def test_vless_reality_outbound():
    config = _build(
        {
            "protocol": "vless",
            "uuid": UUID,
            "address": "1.2.3.4",
            "port": 443,
            "flow": "xtls-rprx-vision",
            "network": "tcp",
            "security": "reality",
            "realityConfig": {
                "publicKey": "PUB",
                "shortId": "ab",
                "serverName": "example.com",
                "fingerprint": "chrome",
                "spiderX": "/",
            },
        }
    )
    outbound = _proxy_outbound(config)
    assert outbound["protocol"] == "vless"
    user = outbound["settings"]["vnext"][0]["users"][0]
    assert user == {"id": UUID, "encryption": "none", "flow": "xtls-rprx-vision"}
    reality = outbound["streamSettings"]["realitySettings"]
    assert reality["publicKey"] == "PUB"
    assert reality["spiderX"] == "/"
    # Client config must never contain server-side REALITY keys.
    assert "privateKey" not in reality
    assert "dest" not in reality


def test_legacy_profile_without_protocol_defaults_to_vless():
    config = _build(
        {"uuid": UUID, "address": "example.com", "port": 443, "security": "none"}
    )
    outbound = _proxy_outbound(config)
    assert outbound["protocol"] == "vless"
    assert outbound["streamSettings"]["network"] == "tcp"


def test_vless_ws_honors_path_and_host():
    config = _build(
        {
            "protocol": "vless",
            "uuid": UUID,
            "address": "example.com",
            "port": 443,
            "network": "ws",
            "security": "tls",
            "transport": {"path": "/ws", "host": "cdn.example.com"},
            "tlsConfig": {"serverName": "cdn.example.com", "alpn": ["h2"]},
        }
    )
    stream = _proxy_outbound(config)["streamSettings"]
    assert stream["wsSettings"] == {"path": "/ws", "host": "cdn.example.com"}
    assert stream["tlsSettings"]["serverName"] == "cdn.example.com"
    assert stream["tlsSettings"]["alpn"] == ["h2"]
    assert "allowInsecure" not in stream["tlsSettings"]


def test_tls_server_name_falls_back_to_transport_host_then_address():
    profile = {
        "protocol": "vless",
        "uuid": UUID,
        "address": "1.2.3.4",
        "port": 443,
        "network": "ws",
        "security": "tls",
        "transport": {"host": "cdn.example.com"},
    }
    stream = _proxy_outbound(_build(profile))["streamSettings"]
    assert stream["tlsSettings"]["serverName"] == "cdn.example.com"

    profile.pop("transport")
    stream = _proxy_outbound(_build(profile))["streamSettings"]
    assert stream["tlsSettings"]["serverName"] == "1.2.3.4"


def test_grpc_httpupgrade_xhttp_kcp_settings():
    base = {"protocol": "vless", "uuid": UUID, "address": "h.io", "port": 443}

    grpc = _proxy_outbound(
        _build(
            {
                **base,
                "network": "grpc",
                "transport": {"serviceName": "svc", "multiMode": True},
            }
        )
    )["streamSettings"]
    assert grpc["grpcSettings"] == {"serviceName": "svc", "multiMode": True}

    hu = _proxy_outbound(
        _build({**base, "network": "httpupgrade", "transport": {"path": "/up"}})
    )["streamSettings"]
    assert hu["httpupgradeSettings"] == {"path": "/up"}

    xh = _proxy_outbound(
        _build(
            {
                **base,
                "network": "xhttp",
                "transport": {"path": "/xh", "mode": "packet-up"},
            }
        )
    )["streamSettings"]
    assert xh["xhttpSettings"] == {"path": "/xh", "mode": "packet-up"}

    kcp = _proxy_outbound(
        _build(
            {
                **base,
                "network": "kcp",
                "transport": {"headerType": "dtls", "seed": "s"},
            }
        )
    )["streamSettings"]
    assert kcp["kcpSettings"] == {"header": {"type": "dtls"}, "seed": "s"}


def test_vmess_outbound():
    config = _build(
        {
            "protocol": "vmess",
            "uuid": UUID,
            "address": "example.com",
            "port": 443,
            "network": "ws",
            "security": "tls",
            "alterId": 0,
            "vmessSecurity": "aes-128-gcm",
            "transport": {"path": "/vm"},
        }
    )
    outbound = _proxy_outbound(config)
    assert outbound["protocol"] == "vmess"
    user = outbound["settings"]["vnext"][0]["users"][0]
    assert user == {"id": UUID, "alterId": 0, "security": "aes-128-gcm"}


def test_trojan_outbound():
    config = _build(
        {
            "protocol": "trojan",
            "password": "p@ss",
            "address": "example.com",
            "port": 443,
            "network": "tcp",
            "security": "tls",
        }
    )
    outbound = _proxy_outbound(config)
    assert outbound["protocol"] == "trojan"
    assert outbound["settings"]["servers"] == [
        {"address": "example.com", "port": 443, "password": "p@ss"}
    ]
    assert outbound["streamSettings"]["tlsSettings"]["serverName"] == "example.com"


def test_shadowsocks_outbound():
    config = _build(
        {
            "protocol": "shadowsocks",
            "method": "aes-256-gcm",
            "password": "pw",
            "address": "1.2.3.4",
            "port": 8388,
            "network": "tcp",
            "security": "none",
        }
    )
    outbound = _proxy_outbound(config)
    assert outbound["protocol"] == "shadowsocks"
    assert outbound["settings"]["servers"] == [
        {"address": "1.2.3.4", "port": 8388, "method": "aes-256-gcm", "password": "pw"}
    ]


def test_socks_outbound_with_credentials():
    config = _build(
        {
            "protocol": "socks",
            "username": "alice",
            "password": "pw",
            "address": "192.168.1.5",
            "port": 1080,
            "network": "tcp",
            "security": "none",
        }
    )
    outbound = _proxy_outbound(config)
    assert outbound["protocol"] == "socks"
    assert outbound["settings"]["servers"] == [
        {
            "address": "192.168.1.5",
            "port": 1080,
            "users": [{"user": "alice", "pass": "pw"}],
        }
    ]
    assert outbound["streamSettings"]["network"] == "tcp"
    assert outbound["streamSettings"]["security"] == "none"


def test_socks_outbound_without_credentials_omits_users():
    config = _build(
        {"protocol": "socks", "address": "192.168.1.5", "port": 1080}
    )
    server = _proxy_outbound(config)["settings"]["servers"][0]
    assert server == {"address": "192.168.1.5", "port": 1080}


def test_socks_outbound_never_negotiates_tls():
    # A stored profile claiming TLS must not produce tlsSettings: plain SOCKS5
    # has no transport security, and pretending otherwise would fail to dial.
    config = _build(
        {
            "protocol": "socks",
            "address": "192.168.1.5",
            "port": 1080,
            "security": "tls",
        }
    )
    stream = _proxy_outbound(config)["streamSettings"]
    assert stream["security"] == "none"
    assert "tlsSettings" not in stream


def test_unsupported_protocol_raises():
    with pytest.raises(ValueError):
        _build({"protocol": "hysteria2", "address": "h.io", "port": 443})


def test_sniffing_and_private_bypass_always_present():
    config = _build(
        {"protocol": "vless", "uuid": UUID, "address": "1.2.3.4", "port": 443}
    )
    for inbound in config["inbounds"]:
        if inbound["tag"] == "api":
            continue
        assert inbound["sniffing"]["enabled"] is True
        assert "quic" in inbound["sniffing"]["destOverride"]
    tags = [o["tag"] for o in config["outbounds"]]
    assert tags == ["proxy", "direct"]
    rules = config["routing"]["rules"]
    # The API rule must come before the private-IP bypass (its destination
    # is 127.0.0.1), which must come before everything else.
    assert rules[0] == {"type": "field", "inboundTag": ["api"], "outboundTag": "api"}
    assert rules[1]["ip"] == ["geoip:private"]
    assert rules[1]["outboundTag"] == "direct"
    # IP-literal non-TUN profile needs no dns/bootstrap section, but still marks proxy.
    assert "dns" not in config
    assert _proxy_outbound(config)["streamSettings"]["sockopt"] == {"mark": 0x5852}


def test_domain_server_emits_marked_bootstrap_dns_with_skip_fallback(monkeypatch):
    monkeypatch.setattr(
        "backend.src.xray_manager.system_bootstrap_dns",
        lambda: ["192.168.1.1", "9.9.9.9"],
    )
    config = _build(
        {"protocol": "vless", "uuid": UUID, "address": "vpn.example.com", "port": 443}
    )
    assert _proxy_outbound(config)["streamSettings"]["sockopt"] == {
        "mark": 0x5852,
        "domainStrategy": "UseIP",
    }
    bootstrap = next(o for o in config["outbounds"] if o["tag"] == "bootstrap")
    assert bootstrap["protocol"] == "freedom"
    assert bootstrap["streamSettings"]["sockopt"] == {"mark": 0x5852}

    dns_servers = config["dns"]["servers"]
    assert dns_servers[0] == {
        "address": "192.168.1.1",
        "domains": ["full:vpn.example.com"],
        "skipFallback": True,
        "tag": "dns-direct",
    }
    assert dns_servers[1] == {
        "address": "9.9.9.9",
        "domains": ["full:vpn.example.com"],
        "skipFallback": True,
        "tag": "dns-direct",
    }
    assert {"address": "1.1.1.1", "tag": "dns-proxy"} in dns_servers
    assert {"address": "8.8.8.8", "tag": "dns-proxy"} in dns_servers

    rules = config["routing"]["rules"]
    assert rules[0] == {"type": "field", "inboundTag": ["api"], "outboundTag": "api"}
    assert rules[1] == {
        "type": "field",
        "inboundTag": ["dns-direct"],
        "outboundTag": "bootstrap",
    }
    assert rules[2] == {
        "type": "field",
        "inboundTag": ["dns-proxy"],
        "outboundTag": "proxy",
    }


def test_stats_service_enabled():
    config = _build(
        {"protocol": "vless", "uuid": UUID, "address": "h.io", "port": 443}
    )
    assert config["stats"] == {}
    assert config["policy"]["system"]["statsOutboundUplink"] is True
    assert config["policy"]["system"]["statsOutboundDownlink"] is True
    assert config["api"] == {"tag": "api", "services": ["StatsService"]}
    api_inbound = next(i for i in config["inbounds"] if i["tag"] == "api")
    assert api_inbound["listen"] == "127.0.0.1"
    assert api_inbound["protocol"] == "dokodemo-door"


def test_direct_outbound_uses_sockopt_domain_strategy():
    config = _build(
        {"protocol": "vless", "uuid": UUID, "address": "h.io", "port": 443}
    )
    direct = next(o for o in config["outbounds"] if o["tag"] == "direct")
    assert direct["protocol"] == "freedom"
    assert direct["settings"] == {}
    assert direct["streamSettings"]["sockopt"] == {"domainStrategy": "UseIP"}
    assert "mark" not in direct["streamSettings"]["sockopt"]


def test_tun_mode_adds_inbound_rule_and_sockopt(monkeypatch):
    monkeypatch.setattr(
        "backend.src.xray_manager.system_bootstrap_dns", lambda: ["192.168.1.1"]
    )
    config = _build(
        {"protocol": "vless", "uuid": UUID, "address": "h.io", "port": 443},
        tun_mode=True,
        outbound_interface="wlan0",
    )
    tun_inbound = next(i for i in config["inbounds"] if i["protocol"] == "tun")
    assert tun_inbound["tag"] == "tun"
    assert tun_inbound["settings"] == {"name": "xray0"}
    stream = _proxy_outbound(config)["streamSettings"]
    assert stream["sockopt"] == {
        "mark": 0x5852,
        "interface": "wlan0",
        "domainStrategy": "UseIP",
    }
    # direct outbound binds physical interface in TUN mode, intentionally WITHOUT fwmark.
    direct = next(o for o in config["outbounds"] if o["tag"] == "direct")
    assert direct["streamSettings"]["sockopt"] == {
        "domainStrategy": "UseIP",
        "interface": "wlan0",
    }
    bootstrap = next(o for o in config["outbounds"] if o["tag"] == "bootstrap")
    assert bootstrap["streamSettings"]["sockopt"] == {
        "mark": 0x5852,
        "interface": "wlan0",
    }
    assert any(o == {"protocol": "dns", "tag": "dns-out"} for o in config["outbounds"])


def test_tun_dns_and_catchall_rule_precedence(monkeypatch):
    """
    Rules are first-match:
    - Private port-53 on TUN -> dns-out (BEFORE geoip:private -> direct!)
    - Public port-53 on TUN -> proxy (BEFORE geoip:private -> direct!)
    - geoip:private -> direct
    - TUN catch-all -> proxy (AFTER geoip:private -> direct!)
    """
    monkeypatch.setattr(
        "backend.src.xray_manager.system_bootstrap_dns", lambda: ["192.168.1.1"]
    )
    config = _build(
        {"protocol": "vless", "uuid": UUID, "address": "h.io", "port": 443},
        tun_mode=True,
        outbound_interface="wlan0",
    )
    rules = config["routing"]["rules"]
    priv_dns_idx = rules.index(
        {
            "type": "field",
            "inboundTag": ["tun"],
            "port": 53,
            "ip": ["geoip:private"],
            "outboundTag": "dns-out",
        }
    )
    pub_dns_idx = rules.index(
        {"type": "field", "inboundTag": ["tun"], "port": 53, "outboundTag": "proxy"}
    )
    private_idx = rules.index(
        {"type": "field", "ip": ["geoip:private"], "outboundTag": "direct"}
    )
    tun_catchall_idx = rules.index(
        {"type": "field", "inboundTag": ["tun"], "outboundTag": "proxy"}
    )
    assert priv_dns_idx < pub_dns_idx < private_idx < tun_catchall_idx


def test_no_tun_inbound_without_tun_mode():
    config = _build(
        {"protocol": "vless", "uuid": UUID, "address": "h.io", "port": 443}
    )
    assert all(i["protocol"] != "tun" for i in config["inbounds"])


def _tls_stream(tls_config):
    profile = {
        "protocol": "vless",
        "uuid": UUID,
        "address": "example.com",
        "port": 443,
        "network": "tcp",
        "security": "tls",
        "tlsConfig": tls_config,
    }
    return _proxy_outbound(_build(profile))["streamSettings"]


def test_allow_insecure_is_never_emitted_into_the_xray_config():
    # xray-core removed the key and refuses to load a config that still has it,
    # which would take down the core for every profile, not just this one.
    stream = _tls_stream({"serverName": "example.com", "allowInsecure": True})
    assert "allowInsecure" not in stream["tlsSettings"]
    assert stream["tlsSettings"]["serverName"] == "example.com"


def test_pinned_peer_cert_sha256_is_forwarded():
    pin = "a" * 64
    stream = _tls_stream({"serverName": "example.com", "pinnedPeerCertSha256": pin})
    assert stream["tlsSettings"]["pinnedPeerCertSha256"] == pin


def test_verify_peer_cert_by_name_is_forwarded():
    stream = _tls_stream(
        {"serverName": "example.com", "verifyPeerCertByName": "a.example.com"}
    )
    assert stream["tlsSettings"]["verifyPeerCertByName"] == "a.example.com"


def test_tls_settings_stay_minimal_without_pinning():
    stream = _tls_stream({"serverName": "example.com"})
    assert stream["tlsSettings"] == {"serverName": "example.com"}
