#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# NAT simulations in network namespaces (root, Linux, nftables). Each scenario builds an "internet"
# (203.0.113.0/24, 2001:db8::/64) with the rendezvous at 203.0.113.10, two home routers and two
# devices, dials A -> B with luma-hop-net and prints one JSON line: route, setup time, RTT.
#
#   tests/netns-nat.sh BIN_DIR SCENARIO [DELAY_MS]
#
# Router types: full (endpoint-independent mapping and filtering), restricted (EIM, filter by address),
# port (EIM, filter by address and port: Linux's default), symmetric (a new port per destination),
# cgnat (port-restricted home router behind a port-restricted carrier NAT in 100.64.0.0/10).
# Scenarios: lan, <typeA>-<typeB>, v6, migrate, sym-sym-norelay. DELAY_MS adds one-way delay on each
# router's WAN (netem) so RTTs look like a real path.
# SIGNALS=external runs Hop's production configuration: the rendezvous only reflects (--reflector-only),
# there is no relay, and offers travel over another channel (FIFOs here; the account's Hop room on
# Connect Sync's live relay in luma-hop).
set -euo pipefail
bin=$1
scenario=$2
delay=${3:-0}
P=hn
ns() { ip netns exec "$P-$1" "${@:2}"; }
cleanup() {
  for n in $(ip netns list | awk '{print $1}' | grep "^$P-" || true); do
    ip netns pids "$n" 2>/dev/null | xargs -r kill 2>/dev/null || true
    ip netns del "$n" 2>/dev/null || true
  done
}
trap cleanup EXIT
cleanup
work=$(mktemp -d)
mk() { ip netns add "$P-$1"; ns "$1" ip link set lo up; ns "$1" sysctl -qw net.ipv6.conf.all.accept_dad=0 net.ipv6.conf.default.accept_dad=0; }
# veth between namespaces: link NS1 IF1 NS2 IF2
link() { ip link add "$P-x$$" type veth peer name "$P-y$$"; ip link set "$P-x$$" netns "$P-$1" name "$2"; ip link set "$P-y$$" netns "$P-$3" name "$4"; ns "$1" ip link set "$2" up; ns "$3" ip link set "$4" up; }
port_of_bridge() { ns "$1" ip link set "$2" master br0; }

mk inet
ns inet ip link add br0 type bridge
ns inet ip link set br0 up
mk rv
link rv eth0 inet rv0; port_of_bridge inet rv0
ns rv ip addr add 203.0.113.10/24 dev eth0
ns rv ip -6 addr add 2001:db8::10/64 dev eth0 nodad

# router NAME WAN4 WAN6 LANPREFIX(10.1.0) LAN6(2001:db8:a) [UPLINK_NS UPLINK_BRIDGE_IF]
router() {
  local name=$1 wan4=$2 wan6=$3 lan=$4 lan6=$5 up=${6:-inet}
  mk "$name"
  link "$name" wan "$up" "$name-w"
  ns "$up" ip link set "$name-w" master br0
  ns "$name" ip addr add "$wan4" dev wan
  [ -n "$wan6" ] && ns "$name" ip -6 addr add "$wan6" dev wan nodad
  ns "$name" ip link add br0 type bridge
  ns "$name" ip link set br0 up
  ns "$name" ip addr add "$lan.1/24" dev br0
  [ -n "$lan6" ] && ns "$name" ip -6 addr add "$lan6::1/64" dev br0 nodad
  ns "$name" sysctl -qw net.ipv4.ip_forward=1 net.ipv6.conf.all.forwarding=1
  if [ "$delay" != 0 ]; then ns "$name" tc qdisc add dev wan root netem delay "${delay}ms"; fi
}
host() { # host NAME ROUTER LANIP [LAN6IP]
  mk "$1"
  link "$1" eth0 "$2" "$1-l"; ns "$2" ip link set "$1-l" master br0
  ns "$1" ip addr add "$3/24" dev eth0
  ns "$1" ip route add default via "${3%.*}.1"
  if [ -n "${4:-}" ]; then ns "$1" ip -6 addr add "$4/64" dev eth0 nodad; ns "$1" ip -6 route add default via "${4%::*}::1"; fi
}
# nat ROUTER TYPE WANIP INSIDE_HOST
nat() {
  local r=$1 type=$2 wan=$3 inside=$4
  local n=(ip netns exec "$P-$r" nft)
  "${n[@]}" add table ip nat
  "${n[@]}" add chain ip nat post '{ type nat hook postrouting priority 100 ; }'
  "${n[@]}" add chain ip nat pre '{ type nat hook prerouting priority -100 ; }'
  case $type in
    full)
      "${n[@]}" add rule ip nat post oif wan snat to "$wan"
      "${n[@]}" add rule ip nat pre iif wan udp dport 1024-65535 dnat to "$inside" ;;
    restricted)
      "${n[@]}" add set ip nat seen '{ type ipv4_addr ; flags timeout ; timeout 120s ; }'
      "${n[@]}" add chain ip nat forwarding '{ type filter hook forward priority 0 ; }'
      "${n[@]}" add rule ip nat forwarding oif wan update @seen '{ ip daddr }'
      "${n[@]}" add rule ip nat post oif wan snat to "$wan"
      "${n[@]}" add rule ip nat pre iif wan ip saddr @seen udp dport 1024-65535 dnat to "$inside" ;;
    port|cgnat)
      "${n[@]}" add rule ip nat post oif wan snat to "$wan" ;;
    symmetric)
      "${n[@]}" add rule ip nat post oif wan snat to "$wan" fully-random ;;
  esac
  # Every home router drops unsolicited WAN input (as router firewalls do), so a peer's early probe never
  # becomes a conntrack entry on the router itself.
  "${n[@]}" add table inet rin
  "${n[@]}" add chain inet rin input '{ type filter hook input priority 0 ; policy drop ; }'
  "${n[@]}" add rule inet rin input ct state established,related accept
  "${n[@]}" add rule inet rin input iif != wan accept
  "${n[@]}" add rule inet rin input meta l4proto '{ icmp, ipv6-icmp }' accept
  # Every home router: a stateful IPv6 firewall (outbound and replies only).
  "${n[@]}" add table ip6 filt
  "${n[@]}" add chain ip6 filt forwarding '{ type filter hook forward priority 0 ; policy drop ; }'
  "${n[@]}" add rule ip6 filt forwarding ct state established,related accept
  "${n[@]}" add rule ip6 filt forwarding iif br0 accept
  "${n[@]}" add rule ip6 filt forwarding icmpv6 type '{ echo-request, packet-too-big }' accept
}
v6routes() { # every v6 prefix reachable over the internet bridge
  ns rv ip -6 route add 2001:db8:a::/64 via 2001:db8::1
  ns rv ip -6 route add 2001:db8:b::/64 via 2001:db8::2
  ns ra ip -6 route add 2001:db8:b::/64 via 2001:db8::2
  ns rb ip -6 route add 2001:db8:a::/64 via 2001:db8::1
}

typeA=port; typeB=port; v6=0; relay=1; migrate=0; lanpeer=0
case $scenario in
  lan) lanpeer=1 ;;
  v6) v6=1 ;;
  migrate) typeA=full; migrate=1 ;;
  sym-sym-norelay) typeA=symmetric; typeB=symmetric; relay=0 ;;
  *-*) typeA=${scenario%-*}; typeB=${scenario#*-} ;;
esac
six() { [ "$v6" = 1 ] && echo "$1" || echo ""; }

if [ "$typeA" = cgnat ]; then
  router cgn 203.0.113.3/24 "" 100.64.0 "" inet
  nat cgn port 203.0.113.3 100.64.0.2
  router ra 100.64.0.2/24 "" 10.1.0 ""  cgn
  ns ra ip route add default via 100.64.0.1
  nat ra port 100.64.0.2 10.1.0.2
else
  router ra 203.0.113.1/24 "$(six 2001:db8::1/64)" 10.1.0 "$(six 2001:db8:a)"
  ns ra ip route add default via 203.0.113.254 2>/dev/null || true
  nat ra "$typeA" 203.0.113.1 10.1.0.2
fi
router rb 203.0.113.2/24 "$(six 2001:db8::2/64)" 10.2.0 "$(six 2001:db8:b)"
nat rb "$typeB" 203.0.113.2 10.2.0.2
[ "$v6" = 1 ] && v6routes
host a ra 10.1.0.2 "$(six 2001:db8:a::2)"
if [ "$lanpeer" = 1 ]; then
  host b ra 10.1.0.3
else
  host b rb 10.2.0.2 "$(six 2001:db8:b::2)"
fi
if [ "$migrate" = 1 ]; then
  # B is also on A's LAN (home Wi-Fi) while its default route is its own uplink.
  link b eth1 ra b-l2; ns ra ip link set b-l2 master br0
  ns b ip addr add 10.1.0.9/24 dev eth1
fi

acct=$(printf '%064d' 7)
for d in a b; do "$bin/luma-hop-net" key --key "$work/$d.key" >"$work/$d.pub"; done
printf '%s %s\n%s %s\n' "$acct" "$(cat "$work/a.pub")" "$acct" "$(cat "$work/b.pub")" >"$work/admit"
cat "$work/a.pub" "$work/b.pub" >"$work/trust"
if [ "${SIGNALS:-}" = external ]; then
  ns rv "$bin/luma-hop-rendezvous" --listen 0.0.0.0:3478 --reflector-only >"$work/rv.log" 2>&1 &
  mkfifo "$work/ab" "$work/ba"
  common=(--trust "$work/trust" --reflector 203.0.113.10:3478 --account "$acct" --no-port-mapping --no-relay)
  sig_b=(--signal-in "$work/ab" --signal-out "$work/ba"); sig_a=(--signal-in "$work/ba" --signal-out "$work/ab")
else
  ns rv "$bin/luma-hop-rendezvous" --listen 0.0.0.0:3478 --admit "$work/admit" >"$work/rv.log" 2>&1 &
  common=(--trust "$work/trust" --rendezvous 203.0.113.10:3478 --account "$acct" --no-port-mapping)
  [ "$relay" = 1 ] || common+=(--no-relay)
  sig_b=(); sig_a=()
fi
sleep 0.3
RUST_LOG=${RUST_LOG:-info} ns b "$bin/luma-hop-net" serve --key "$work/b.key" "${common[@]}" ${sig_b[@]+"${sig_b[@]}"} >"$work/b.log" 2>&1 &
sleep 0.5
watch=0; [ "$migrate" = 1 ] && watch=24
if [ "$migrate" = 1 ]; then
  ( sleep 9; ns b ip link del eth1; sleep 9; link b eth1 ra b-l3; ns ra ip link set b-l3 master br0; ns b ip addr add 10.1.0.9/24 dev eth1 ) &
fi
set +e
t0=$(date +%s%N)
RUST_LOG=${RUST_LOG:-info} ns a "$bin/luma-hop-net" dial --key "$work/a.key" --peer "$(cat "$work/b.pub")" --pings 50 --watch "$watch" "${common[@]}" ${sig_a[@]+"${sig_a[@]}"} 2>"$work/a.log" >"$work/a.out"
rc=$?
dial_ms=$(( ($(date +%s%N) - t0) / 1000000 ))
set -e
if [ "$migrate" = 1 ]; then
  head -1 "$work/a.out" | jq -c --arg s "$scenario" '{scenario:$s, ok, setup_ms, route:.route.route}'
  tail -n +2 "$work/a.out" | jq -c '{t:(.t_s|floor), ok:.echo_ok, echo_ms:(.echo_ms*10|round/10), route, remote}'
else
  jq -c --arg s "$scenario" --arg d "$delay" --arg t "$dial_ms" '{scenario:$s, wan_delay_ms:($d|tonumber), dial_ms:($t|tonumber), ok, setup_ms:(.setup_ms // null), route:(.route.route // null), remote:(.route.remote // null), rtt_median_ms:(.rtt.median_ms // null), rtt_p95_ms:(.rtt.p95_ms // null), mapping:(.local.mapping // null), error:(.error // null)}' "$work/a.out"
fi
if [ -n "${KEEP_LOGS:-}" ]; then mkdir -p "$KEEP_LOGS/$scenario"; cp "$work"/*.log "$work/a.out" "$KEEP_LOGS/$scenario/"; fi
rm -rf "$work"
exit $rc
