"""Linha de comando do Ponte.

Exemplos:
    ponte devices
    ponte ls /DCIM/100APPLE
    ponte pull /DCIM ~/Imagens/iPhone --verify hash
    ponte push relatorio.pdf /Documents --app com.exemplo.app
    ponte apps
    ponte pull /sdcard/Download ~/Android      (caminhos do Android)
Use `--demo` antes do subcomando para testar sem aparelho.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from ponte import __version__
from ponte.core.backend import DeviceError, DeviceManager, DeviceSession, get_manager
from ponte.core.paths import UnsafePathError
from ponte.core.transfer import (
    CancelToken,
    ConflictPolicy,
    TransferEngine,
    TransferProgress,
    VerifyMode,
    format_eta,
    format_size,
)


def _pick_device(manager: DeviceManager, udid: str | None) -> str:
    devices = manager.list_devices()
    if not devices:
        raise DeviceError(" ".join(["Nenhum aparelho conectado. Conecte o cabo e desbloqueie o aparelho.",
                                    *getattr(manager, "problems", ())]))
    if udid:
        match = [d for d in devices if d.udid.startswith(udid)]
        if not match:
            raise DeviceError(f"Aparelho {udid} não encontrado.")
        return match[0].udid
    if len(devices) > 1:
        names = ", ".join(f"{d.name} ({d.udid[:8]})" for d in devices)
        raise DeviceError(f"Mais de um aparelho conectado; use --udid. Encontrados: {names}")
    return devices[0].udid


def _open(manager: DeviceManager, args: argparse.Namespace) -> DeviceSession:
    udid = _pick_device(manager, args.udid)
    if getattr(args, "app", None):
        return manager.open_app(udid, args.app)
    return manager.open_media(udid)


def _progress_printer(quiet: bool):
    def show(p: TransferProgress) -> None:
        if quiet:
            return
        width = 28
        filled = int(width * p.fraction)
        bar = "█" * filled + "░" * (width - filled)
        line = (f"\r{bar} {p.fraction * 100:5.1f}%  {p.files_done}/{p.files_total}  "
                f"{format_size(p.speed)}/s  restam {format_eta(p.eta)}  {p.current[:30]:<30}")
        sys.stderr.write(line)
        sys.stderr.flush()

    return show


def _report(result, quiet: bool) -> int:
    if not quiet:
        sys.stderr.write("\n")
    print(f"Copiados: {len(result.copied)}  Pulados: {len(result.skipped)}  "
          f"Falhas: {len(result.failed)}  ({format_size(result.bytes_copied)} em {result.elapsed:.1f} s)")
    for src, err in result.failed[:20]:
        print(f"  ✗ {src}: {err}", file=sys.stderr)
    if result.cancelled:
        print("Transferência cancelada.", file=sys.stderr)
        return 130
    return 0 if result.ok else 1


def _engine(session: DeviceSession, args: argparse.Namespace) -> TransferEngine:
    return TransferEngine(session, policy=ConflictPolicy(args.conflict), verify=VerifyMode(args.verify))


def cmd_devices(manager: DeviceManager, args: argparse.Namespace) -> int:
    devices = manager.list_devices()
    if not devices:
        print("Nenhum aparelho conectado.")
        for problem in getattr(manager, "problems", ()):
            print(problem, file=sys.stderr)
        return 1
    for d in devices:
        status = "" if d.trusted else f"  [toque em {'Permitir' if d.platform == 'android' else 'Confiar'} no aparelho]"
        print(f"{d.udid}  {d.name}  {d.model}  {d.os_label}  {d.connection.value}{status}")
    return 0


def cmd_apps(manager: DeviceManager, args: argparse.Namespace) -> int:
    apps = manager.list_shared_apps(_pick_device(manager, args.udid))
    if not apps:
        print("Nenhum app com pasta de arquivos acessível.")
    for a in apps:
        print(f"{a.bundle_id:<45} {a.name}")
    return 0


def cmd_ls(manager: DeviceManager, args: argparse.Namespace) -> int:
    session = _open(manager, args)
    try:
        path = args.path or session.home_path
        for e in sorted(session.listdir(path), key=lambda e: (not e.is_dir, e.name.casefold())):
            when = datetime.fromtimestamp(e.mtime).strftime("%d/%m/%Y %H:%M") if e.mtime else ""
            size = "<pasta>" if e.is_dir else format_size(e.size)
            print(f"{size:>10}  {when:16}  {e.name}{'/' if e.is_dir else ''}")
    finally:
        session.close()
    return 0


def cmd_pull(manager: DeviceManager, args: argparse.Namespace) -> int:
    session = _open(manager, args)
    cancel = CancelToken()
    try:
        engine = _engine(session, args)
        entries = [session.stat(p) for p in args.sources]
        dest = Path(args.dest).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        items = engine.plan_download(entries, dest, cancel)
        result = engine.run(items, _progress_printer(args.quiet), cancel)
    except KeyboardInterrupt:
        cancel.cancel()
        print("\nCancelado.", file=sys.stderr)
        return 130
    finally:
        session.close()
    return _report(result, args.quiet)


def cmd_push(manager: DeviceManager, args: argparse.Namespace) -> int:
    session = _open(manager, args)
    cancel = CancelToken()
    try:
        engine = _engine(session, args)
        sources = [Path(s).expanduser() for s in args.sources]
        missing = [s for s in sources if not s.exists()]
        if missing:
            raise DeviceError(f"Arquivo local não encontrado: {missing[0]}")
        items = engine.plan_upload(sources, args.dest, cancel)
        result = engine.run(items, _progress_printer(args.quiet), cancel)
    except KeyboardInterrupt:
        cancel.cancel()
        print("\nCancelado.", file=sys.stderr)
        return 130
    finally:
        session.close()
    return _report(result, args.quiet)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ponte",
                                description="Arquivos entre o celular (iPhone, iPad ou Android) e o computador.")
    p.add_argument("--version", action="version", version=f"Ponte {__version__}")
    p.add_argument("--demo", action="store_true", help="usa aparelhos simulados")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser, app: bool = True) -> None:
        sp.add_argument("--udid", help="aparelho (começo do identificador) quando houver mais de um")
        if app:
            sp.add_argument("--app", help="identificador de um app com pasta de arquivos (veja: ponte apps)")

    def transfer_opts(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--conflict", choices=[c.value for c in ConflictPolicy], default="rename")
        sp.add_argument("--verify", choices=[v.value for v in VerifyMode], default="size")
        sp.add_argument("-q", "--quiet", action="store_true")

    common(sub.add_parser("devices", help="lista aparelhos"), app=False)
    common(sub.add_parser("apps", help="lista apps com pasta de arquivos"), app=False)
    ls = sub.add_parser("ls", help="lista uma pasta do aparelho")
    ls.add_argument("path", nargs="?")
    common(ls)
    pull = sub.add_parser("pull", help="copia do aparelho para o computador")
    pull.add_argument("sources", nargs="+")
    pull.add_argument("dest")
    common(pull)
    transfer_opts(pull)
    push = sub.add_parser("push", help="copia do computador para o aparelho")
    push.add_argument("sources", nargs="+")
    push.add_argument("dest")
    common(push)
    transfer_opts(push)
    return p


COMMANDS = {"devices": cmd_devices, "apps": cmd_apps, "ls": cmd_ls, "pull": cmd_pull, "push": cmd_push}


def main(argv: list[str] | None = None, manager: DeviceManager | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        manager = manager or get_manager(demo=args.demo)
        return COMMANDS[args.command](manager, args)
    except (DeviceError, UnsafePathError, OSError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
