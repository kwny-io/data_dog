"""Bootstrap the first local console administrator. No password flags or defaults."""

import argparse
import getpass
import os
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from data_dog.service.admin_users import (  # noqa: E402
    AccountError,
    create_initial_admin,
    site_tenant,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="交互创建本站首个系统管理员")
    parser.add_argument("--username", help="登录名，省略时交互输入")
    args = parser.parse_args(argv)
    tenant = site_tenant()
    if not tenant or not Path(os.getenv("DD_ADMIN_DIR", "").strip()).is_absolute():
        print("请先设置 DD_ADMIN_TENANT 和绝对路径 DD_ADMIN_DIR。", file=sys.stderr)
        return 1
    try:
        username = args.username or input("管理员登录名 > ").strip()
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("新密码（12～128 个字符）> ")
            if getpass.getpass("再次输入密码 > ") != password:
                print("两次密码不一致，未创建账号。", file=sys.stderr)
                return 1
        create_initial_admin(tenant, username, password)
    except AccountError as exc:
        print(
            {
                "already_initialized": "本站已经初始化，请登录后管理账号。",
                "invalid_username": "请使用 1～48 位字母、数字、点、短横线或下划线，以字母或数字开头且不含连续点。",
                "invalid_password": "密码须为 12～128 个字符，不能全为空白。",
            }.get(exc.reason, "无法初始化，请检查站点绑定、目录权限和存储状态。"),
            file=sys.stderr,
        )
        return 1
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt, OSError):
        print("输入取消或终端无法隐藏密码。", file=sys.stderr)
        return 1
    print("系统管理员创建成功，请到 /login 登录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
