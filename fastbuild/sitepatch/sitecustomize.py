"""可选：缩短官方 tri 开头的固定等待（官方 settle_s=15.0，grab_flow.py 没有开放这个参数）。

不改官方文件。只有 fastbuild 在 config/fastbuild.yaml 里设了 fast.tri_settle_s 时，才会把本目录放到
PYTHONPATH 最前面并设环境变量 FAST_TRI_SETTLE_S；Python 启动时自动导入本文件，
等官方 lite_grasp_agent.pipeline 导入完，把 refine_target_by_tri 的 settle_s 默认值换掉。
grab_flow.py 调 refine_target_by_tri 时不传 settle_s，所以用的就是这个默认值；
显式传了 settle_s 的地方（比如侧抓）不受影响。

本文件会遮住系统自带的 sitecustomize（Ubuntu 上是 apport 的异常钩子），所以最后会接着导入它。
改小等待之前，必须按 docs/抓放误差排查与修正.md 第 5 步做三次重复性验收。
"""
import os
import sys


def _install() -> None:
    raw = os.environ.get("FAST_TRI_SETTLE_S")
    if not raw:
        return
    try:
        settle = float(raw)
    except ValueError:
        return
    if not (1.0 <= settle <= 15.0):
        return
    import importlib.abc
    import importlib.machinery
    import inspect

    target = "lite_grasp_agent.pipeline"

    def patch(mod) -> None:
        fn = getattr(mod, "refine_target_by_tri", None)
        if fn is None or not fn.__defaults__:
            return
        names = [p.name for p in inspect.signature(fn).parameters.values()
                 if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        first = len(names) - len(fn.__defaults__)
        if "settle_s" not in names[first:]:
            return
        i = names.index("settle_s") - first
        old = fn.__defaults__[i]
        d = list(fn.__defaults__)
        d[i] = settle
        fn.__defaults__ = tuple(d)
        sys.stderr.write(f"[fastbuild] tri settle_s 默认值 {old} -> {settle}\n")

    class Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target_=None):
            if name != target:
                return None
            for f in sys.meta_path:
                if f is self or not hasattr(f, "find_spec"):
                    continue
                spec = f.find_spec(name, path, target_)
                if spec is not None and spec.loader is not None:
                    orig = spec.loader.exec_module

                    def exec_module(module, _orig=orig):
                        _orig(module)
                        patch(module)

                    spec.loader.exec_module = exec_module
                    return spec
            return None

    sys.meta_path.insert(0, Finder())


def _chain_system_sitecustomize() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    saved = list(sys.path)
    mod = sys.modules.pop("sitecustomize", None)
    try:
        sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != here]
        import importlib
        importlib.import_module("sitecustomize")
    except Exception:  # noqa: BLE001 - 系统没有 sitecustomize 也没关系
        pass
    finally:
        sys.path[:] = saved
        if mod is not None:
            sys.modules["sitecustomize"] = mod


_install()
_chain_system_sitecustomize()
