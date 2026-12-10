"""Command-line interface for LMR (works without the Web UI)."""
import argparse
import json
import os
import sys
import time
import webbrowser

from . import __version__
from . import adapters as adapters_mod
from . import config as cfg
from . import discovery
from . import environment
from .gateway import Gateway, serve


def cmd_status(g: Gateway, args) -> None:
    info = g.active_info()
    gw = g.config["gateway"]
    print(f"LMR {__version__}  gateway http://{gw['host']}:{gw['port']}")
    if info["running"]:
        print(f"  后端运行中: {info['model_name']} | engine={info['engine']} | port={info['port']} | pid={info['pid']}")
    else:
        print("  后端: 未启动（首次 API 请求将按 model 自动拉起）")
    print(f"  路由数: {len(g.config.get('routes', []))} | 配置: {cfg.config_path()}")


def cmd_engines(g: Gateway, args) -> None:
    results = adapters_mod.detect_engines(g.config)
    print(f"{'引擎':<12} {'内置':<6} {'状态':<8} {'可执行文件':<40} 版本")
    for e in results:
        print(f"{e['name']:<12} {'是' if e['builtin'] else '否':<6} "
              f"{'已安装' if e['found'] else '未安装':<8} {(e['executable'] or '-'):<40} {e['version'][:40]}")


def cmd_discover(g: Gateway, args) -> None:
    roots = args.roots or [str(cfg.app_dir())]
    models = discovery.scan_models(roots)
    print(f"在 {roots} 找到 {len(models)} 个模型:")
    for m in models[:50]:
        print(f"  [{m['format']:<10}] {discovery.format_size(m['size_bytes']):>10}  {m['path']}")
    if args.apply:
        cfg_data = g.config
        existing = {r.get("model_path") for r in cfg_data.get("routes", [])}
        added = 0
        for m in models:
            if m["path"] in existing:
                continue
            name = m["name"].rsplit(".", 1)[0]
            cfg_data.setdefault("routes", []).append({
                "id": f"auto-{int(time.time())}-{added}",
                "name": name,
                "aliases": [],
                "engine": "llama.cpp",
                "model_path": m["path"],
                "port": 51000 + added,
                "ctx": 8192,
                "ngl": 99,
            })
            added += 1
        g.save()
        print(f"已添加 {added} 条路由到配置")


def cmd_routes(g: Gateway, args) -> None:
    routes = g.config.get("routes", [])
    if not routes:
        print("还没有路由。用 Web 控制台或 `lmr discover --apply` 添加。")
        return
    for r in routes:
        aliases = ",".join(r.get("aliases", []) or [])
        print(f"  {r['name']:<24} engine={r.get('engine'):<10} port={r.get('port')} "
              f"path={r.get('model_path','')} aliases={aliases}")


def cmd_use(g: Gateway, args) -> None:
    route = g.route_by_name(args.model) or g.route_by_id(args.model)
    if not route:
        print(f"找不到路由 '{args.model}'。现有路由:")
        cmd_routes(g, args)
        return
    try:
        port = g.ensure_route(route)
        print(f"已切换到 {route['name']}，后端端口 {port}")
    except Exception as exc:
        print(f"切换失败: {exc}", file=sys.stderr)
        sys.exit(1)


def cmd_stop(g: Gateway, args) -> None:
    g.stop_active()
    print("已停止当前后端")


def cmd_env(g: Gateway, args) -> None:
    print(json.dumps(environment.get_environment(), ensure_ascii=False, indent=2))


def cmd_serve(g: Gateway, args) -> None:
    # ② 启动自动发现：按配置扫描模型目录并补进路由
    added = g.auto_discover_models()
    if added:
        print(f"启动自动发现：新增 {added} 条路由", flush=True)
    configured_host = g.config["gateway"].get("host", "127.0.0.1")
    # allow_lan=true means bind all interfaces unless an explicit host is given.
    if (not args.host) and g.config.get("security", {}).get("allow_lan"):
        configured_host = "0.0.0.0"
    host = args.host or configured_host
    port = args.port or int(g.config["gateway"].get("port", 8080))
    url = f"http://{host}:{port}" if host not in ("0.0.0.0", "::") else f"http://127.0.0.1:{port}"
    print(f"LMR 控制台: {url}", flush=True)
    if not args.no_browser and g.config["settings"].get("browser_open", True):
        webbrowser.open(url)
    try:
        serve(g, host, port)
    except OSError as exc:
        print(f"监听失败: {exc}", file=sys.stderr)
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lmr", description="Local Models Router - 本地大模型多引擎路由网关")
    parser.add_argument("--version", action="version", version=f"LMR {__version__}")
    sub = parser.add_subparsers(dest="command")

    for name, help_text, no_browser in (
        ("serve", "启动网关与 Web 控制台", False),
        ("serve-headless", "启动网关但不打开浏览器", True),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--host", help="监听地址")
        p.add_argument("--port", type=int, help="端口")
        p.set_defaults(func=cmd_serve, no_browser=no_browser)

    sub.add_parser("status", help="查看网关与后端状态").set_defaults(func=cmd_status)
    sub.add_parser("engines", help="检测已安装的引擎").set_defaults(func=cmd_engines)
    sub.add_parser("routes", help="列出路由").set_defaults(func=cmd_routes)
    sub.add_parser("stop", help="停止当前后端").set_defaults(func=cmd_stop)
    sub.add_parser("env", help="输出环境检测报告").set_defaults(func=cmd_env)

    p = sub.add_parser("discover", help="扫描模型文件")
    p.add_argument("roots", nargs="*", help="要扫描的目录")
    p.add_argument("--apply", action="store_true", help="把发现的模型写入路由配置")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("use", help="手动切换到指定模型")
    p.add_argument("model", help="路由名或路由 ID")
    p.set_defaults(func=cmd_use)

    return parser


def main(argv=None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["serve"]
    args = build_parser().parse_args(argv)
    g = Gateway()
    if not hasattr(args, "func"):
        args = build_parser().parse_args(["serve"])
    if not hasattr(args, "host"):
        args.host = None
    if not hasattr(args, "port"):
        args.port = None
    args.func(g, args)


if __name__ == "__main__":
    main()
