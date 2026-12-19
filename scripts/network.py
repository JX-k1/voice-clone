"""Select a private project subnet only after Docker automatic allocation failed."""
import json
import subprocess
from ipaddress import ip_network
from pathlib import Path


def choose(routes, networks):
    occupied = []
    for route in routes:
        dst = route.get("dst", "default")
        if dst not in ("default", "0.0.0.0/0"):
            occupied.append(ip_network(dst, strict=False))
    for network in networks:
        for item in network["IPAM"].get("Config") or []:
            if item.get("Subnet"):
                occupied.append(ip_network(item["Subnet"], strict=False))
    for pool in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
        blocks = [ip_network(pool)]
        for used in occupied:
            if used.version != 4:
                continue
            free = []
            for block in blocks:
                if not block.overlaps(used):
                    free.append(block)
                elif not block.subnet_of(used):
                    free.extend(block.address_exclude(used))
            blocks = free
        for block in sorted(blocks, reverse=True):
            if block.prefixlen <= 28:
                return ip_network((int(block.broadcast_address) - 15, 28))
    raise SystemExit("找不到可用的私有 /28 子网，未改变网络配置")


def main():
    if any(Path(".").glob("*compose.override.y*ml")):
        raise SystemExit("已有 Compose 覆盖文件，未覆盖，请检查 networks.default.ipam")
    routes = json.loads(subprocess.check_output(
        ["ip", "-j", "-4", "route", "show", "table", "all"]
    ))
    ids = subprocess.check_output(["docker", "network", "ls", "-q"], text=True).split()
    networks = json.loads(subprocess.check_output(["docker", "network", "inspect", *ids]))
    subnet = choose(routes, networks)
    with Path("compose.override.yaml").open("x", encoding="utf8") as f:
        f.write(f"networks:\n  default:\n    ipam:\n      config:\n        - subnet: {subnet}\n")
    print(f"已为本项目选择 {subnet}，配置保存在 compose.override.yaml")


if __name__ == "__main__":
    main()
