"""Linux bundle command router. An ordinary application-menu start stays offline."""
import sys
from pathlib import Path


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "recover-chat":
        from unix_frozen_entry import main as desktop
        return (desktop(args, linux_recovery_help=True) if sys.platform == "linux" else desktop(args))
    if args[1:] in (["-h"], ["--help"]):
        print("用法：Dottttt recover-chat --backup /绝对路径/assistant.sqlite "
              "--new-workspace /私有目录/recovered-名称\n只取回确认选择的一段聊天，不会启动助手。")
        return 0
    # This recovery flow is Linux-only, even on hosts whose native paths
    # also start with "/". Reject before inspecting paths or importing Tk
    # and recovery code. Help above is informational on every platform.
    if sys.platform != "linux":
        print("仅支持在 Linux 上取回聊天；未读取备份或创建工作区。", file=sys.stderr)
        return 2
    # Accept only the two literal switches (each once). Do not echo strings
    # from rejected argv, create a window, or examine any filesystem paths.
    if len(args) == 5 and set(args[1::2]) == {"--backup", "--new-workspace"}:
        pairs = dict(zip(args[1::2], args[2::2]))
        paths = tuple(Path(pairs[k]) for k in ("--backup", "--new-workspace"))
        if all(p.anchor == "/" and p != Path("/") and ".." not in p.parts and
               not p.is_relative_to("/opt/dottttt") and str(p).isprintable() for p in paths):
            from linux_recover_chat import main as recover
            return recover(["--backup", str(paths[0]), "--new-workspace", str(paths[1])])
    print("参数无效。请查看 Dottttt recover-chat --help；未读取备份或创建工作区。", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
