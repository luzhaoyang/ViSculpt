"""Native maya.cmds UI. The optional model is an external process, never a scene client."""
from pathlib import Path
import uuid

import maya.cmds as cmds

from . import __version__, host, regions, runner, session


_WINDOW = "viSculptFixedMeshPanel"
_current = None


def _dialog(title, mode, pattern=None):
    options = dict(caption=title, dialogStyle=2, fileMode=mode)
    if pattern:
        options["fileFilter"] = pattern
    paths = cmds.fileDialog2(**options)
    return Path(paths[0]) if paths else None


def _confirm(message):
    return cmds.confirmDialog(title="ViSculpt", message=message, button=["继续", "取消"],
                              defaultButton="取消", cancelButton="取消", dismissString="取消") == "继续"


def _row(labels, commands, callback):
    cmds.rowLayout(numberOfColumns=len(labels), adjustableColumn=len(labels))
    for label, command in zip(labels, commands):
        cmds.button(label=label, height=28, width=142, command=callback(command))
    cmds.setParent("..")


class Panel:
    def __init__(self):
        self.seed = self.lock = self.data = self.folder = None
        self.target = self.points = self.ops = None

    def log(self, message):
        print("[ViSculpt]", message)
        if self is _current and cmds.window(_WINDOW, exists=True):
            cmds.scrollField(self.logbox, edit=True, text=message)

    def callback(self, func):
        def run(*_):
            try:
                func()
            except Exception as exc:
                self.log(str(exc))
                cmds.warning("ViSculpt | " + str(exc))
        return run

    def build(self):
        win = cmds.window(_WINDOW, title="ViSculpt  /  MetaHuman   " + __version__,
                          widthHeight=(505, 735), sizeable=True)
        cmds.scrollLayout(childResizable=True)
        cmds.columnLayout(adjustableColumn=True, rowSpacing=5, columnAttach=("both", 9))

        def heading(title):
            cmds.separator(height=6, style="none")
            cmds.text(label=title, height=27, align="left", font="boldLabelFont",
                      backgroundColor=(0.14, 0.25, 0.29))

        heading("  01    记录身体区域    ·    当前求值帧")
        cmds.text(label="单个 Body 网格，依次选择笔心、额外保护点和允许区。自动锁定开放边。", align="left")
        self.name = cmds.textFieldGrp(label="部位标签", text="身体局部", adjustableColumn=2)
        self.lod = cmds.textFieldGrp(label="LOD 标签", text="LOD0", adjustableColumn=2)
        self.budget = cmds.floatFieldGrp(label="累计上限  mm", value1=2.0, precision=3)
        _row(["记录笔心", "记录保护点（可选）", "清空标记"], [lambda: self.mark("seed"),
             lambda: self.mark("lock"), self.reset], self.callback)
        _row(["冻结当前允许区", "保存区域", "从区域重新采样"], [self.freeze, self.save_region,
             self.restore_region], self.callback)
        self.status = cmds.text(label="尚未记录区域", align="left", height=38, wordWrap=True)

        heading("  02    局部雕刻    ·    每次从冻结的原始形状计算")
        self.brush = cmds.optionMenuGrp(label="笔刷", changeCommand=lambda *_: self.update_mode())
        for name in ("inflate", "move", "relax", "smooth"):
            cmds.menuItem(label=name)
        self.radius = cmds.floatFieldGrp(label="沿边半径  mm", value1=25.0, precision=2)
        self.amount = cmds.floatFieldGrp(label="法线位移  mm", value1=0.4, precision=3)
        self.delta = cmds.floatFieldGrp(label="世界 XYZ  mm", numberOfFields=3,
                                        value1=0.0, value2=0.0, value3=0.4,
                                        precision=3, columnWidth4=(140, 80, 80, 80))
        self.strength = cmds.floatFieldGrp(label="平滑强度  0–1", value1=0.1, precision=3)
        self.update_mode()
        _row(["生成静态预览", "载入提案并预览", "移除预览"], [self.local, self.import_plan,
             self.discard], self.callback)

        heading("  03    四视图与 AI 试雕    ·    可选")
        self.goal = cmds.textFieldGrp(label="目标", text="让肌腹略饱满，保留骨点与邻近轮廓。", adjustableColumn=2)
        _row(["导出本地案例", "请求视觉规划与复核"], [self.export, self.ask], self.callback)
        cmds.text(label="AI 仅生成候选。用「载入提案并预览」选择 proposal.json。", align="left")
        heading("  04    人工验收    ·    不写入源网格或绑定")
        _row(["导出候选与位移", "保留为独立目标"], [self.output, self.keep], self.callback)
        _row(["恢复已导出的当前帧案例", "解除跟踪（保留节点）"], [self.reopen, self.detach], self.callback)
        self.logbox = cmds.scrollField(editable=False, height=92, wordWrap=True,
                                       text="预览与原件重叠，请隔离查看，验收前退出隔离。关闭窗口不会删除节点。")
        cmds.showWindow(win)
        self.refresh()
        return win

    def update_mode(self):
        mode = cmds.optionMenuGrp(self.brush, query=True, value=True)
        for field, enabled in ((self.delta, mode == "move"), (self.amount, mode == "inflate"),
                               (self.strength, mode in ("smooth", "relax"))):
            cmds.floatFieldGrp(field, edit=True, enable=enabled)

    def refresh(self):
        if self.data:
            d = self.data
            line = "%s  •  %s  •  帧 %s  •  累计 %.3g mm  •  %s\n允许 %d   笔心 %d   保护 %d" % (
                d["region"], d["lod"], d["identity"]["frame"], d["max_mm"],
                d["topology_sha256"][:10], len(d["allow"]), len(d["seeds"]), len(d["locked"]))
        else:
            line = "待冻结    笔心 %d    保护 %d" % tuple(
                len(mark["allow"]) if mark else 0 for mark in (self.seed, self.lock))
        cmds.text(self.status, edit=True, label=line)

    def no_preview(self):
        if self.target:
            raise ValueError("请先移除或保留当前预览，再更换区域或方案。")
        if runner.busy():
            raise ValueError("视觉规划进行中，请等待完成。")

    def require_case(self):
        if not self.data:
            raise ValueError("请先冻结允许区。")
        host.assert_current(self.data)

    def reset(self):
        self.no_preview()
        self.data = self.folder = self.seed = self.lock = None
        self.refresh()
        self.log("已清空标记。磁盘案例保持不变。")

    def mark(self, key):
        self.no_preview()
        mark = host.capture()
        setattr(self, key, mark)
        self.data = self.folder = None
        self.refresh()

    def options(self):
        lod = cmds.textFieldGrp(self.lod, query=True, text=True).strip()
        return lod, cmds.floatFieldGrp(self.budget, query=True, value1=True)

    def freeze(self):
        self.no_preview()
        lod, budget = self.options()
        region = cmds.textFieldGrp(self.name, query=True, text=True)
        self.data = regions.from_marks(host.capture(), self.seed, self.lock, budget, region, lod)
        self.folder = None
        self.refresh()
        self.log("已冻结 " + self.data["identity"]["dag"] + "。改变标签或上限后请重新冻结。")

    def save_region(self):
        self.require_case()
        path = _dialog("保存新区域文件", 0, "JSON (*.json)")
        if path:
            session.save_json(path, regions.profile(self.data))
            self.log(str(path))

    def restore_region(self):
        self.no_preview()
        path = _dialog("选择同一网格及 LOD 的区域文件", 1, "JSON (*.json)")
        if not path:
            return
        data = regions.reuse(host.capture(), session.read_json(path), *self.options())
        if _confirm("使用文件中的区域替换当前标记？\n%s · %s · 允许 %d 点，锁定 %d 点\n%s" %
                    (data["region"], data["lod"], len(data["allow"]), len(data["locked"]),
                     data["identity"]["dag"])):
            self.seed = self.lock = self.folder = None
            self.data = data
            cmds.textFieldGrp(self.name, edit=True, text=data["region"])
            self.refresh()
            self.log("已在当前帧重新采样。请核对部位、锁区和笔心。")

    def make_preview(self, ops):
        self.no_preview()
        self.require_case()
        result, metrics = session.evaluate(self.data, ops)
        target = host.preview(self.data, result)
        self.target, self.points, self.ops = target, result, ops
        self.log("%s\n变化 %d 点   保护点变化 0   峰值 %.4f mm   最大行程 %.4f mm\n"
                 "未检测自交，请人工检查接触面和背面。" %
                 (target, metrics["changed_vertices"], metrics["max_mm"], metrics["max_travel_mm"]))

    def local(self):
        self.require_case()
        brush = cmds.optionMenuGrp(self.brush, query=True, value=True)
        op = dict(type=brush, seeds=self.data["seeds"],
                  radius_mm=cmds.floatFieldGrp(self.radius, query=True, value1=True))
        if brush == "move":
            op["delta_mm"] = [cmds.floatFieldGrp(self.delta, query=True, **{"value%d" % i: True})
                              for i in range(1, 4)]
        elif brush == "inflate":
            op["amount_mm"] = cmds.floatFieldGrp(self.amount, query=True, value1=True)
        else:
            op["strength"] = cmds.floatFieldGrp(self.strength, query=True, value1=True)
        self.make_preview([op])

    def import_plan(self):
        self.no_preview()
        self.require_case()
        path = _dialog("选择本次 proposal.json", 1, "JSON (*.json)")
        if path:
            ops = session.read_ops(self.data, path)
            self.make_preview(ops)

    def reopen(self):
        self.no_preview()
        path = _dialog("在原场景和原帧选择自己的 case.json", 1, "JSON (*.json)")
        if not path or path.name != "case.json":
            return
        data = session.load_case(path.parent)
        if not data["protect_border"] or "dag" not in data["identity"]:
            raise ValueError("只能恢复 Maya 面板导出的案例。")
        host.assert_current(data)
        if _confirm("恢复本机原始案例？请勿载入外部修改的案例。\n%s · %s · %d 点 · %.3g mm\n%s" %
                    (data["region"], data["lod"], len(data["allow"]), data["max_mm"],
                     data["identity"]["dag"])):
            self.data, self.folder = data, path.parent
            self.seed = self.lock = None
            cmds.textFieldGrp(self.name, edit=True, text=data["region"])
            cmds.textFieldGrp(self.lod, edit=True, text=data["lod"])
            cmds.floatFieldGrp(self.budget, edit=True, value1=data["max_mm"])
            self.refresh()
            self.log("已恢复本机案例。请选择与此帧对应的 proposal.json。")

    def detach(self):
        if self.target and _confirm("解除跟踪后保留节点及手工修改，不再通过面板移除。"):
            host.release(self.target)
            self.target = self.ops = self.points = None
            self.log("已解除跟踪，场景不变。")

    def discard(self):
        if self.target:
            host.discard(self.target)
            self.target = self.ops = self.points = None
            self.log("已移除预览。")

    def keep(self):
        if not self.target:
            raise ValueError("尚无可保留的预览。")
        host.assert_preview(self.target, self.data, self.points)
        host.release(self.target)
        self.log("已保留 " + self.target + "。这是当前帧静态目标，请自行保存制作场景。")
        self.target = self.ops = self.points = None

    def export(self):
        self.require_case()
        if not self.folder:
            base = _dialog("选择存放私有案例的父目录，将创建新子目录", 3)
            if not base:
                return None
            self.folder = session.save_case(base / ("ViSculpt-" + uuid.uuid4().hex), self.data)
        self.log(str(self.folder))
        return self.folder

    def ask(self):
        self.no_preview()
        goal = cmds.textFieldGrp(self.goal, query=True, text=True).strip()
        if not goal:
            raise ValueError("请输入目标。")
        folder = self.export()
        if folder and _confirm("将向配置的模型服务发送四视图、目标、区域标签、笔刷参数及评语，"
                               "可能产生费用。四视图会包含遮挡部位，请先核对图片、服务地址及素材授权。\n" + str(folder / "views.png")):
            runner.start(folder, goal, lambda success, msg: self.log(
                ("候选待人工复核\n" if success else "未推荐候选\n") + msg))
            self.log("模型在独立进程中规划和复核。完成后手动载入提案。")

    def output(self):
        if not self.target:
            raise ValueError("请先生成预览。")
        host.assert_preview(self.target, self.data, self.points)
        folder = self.export()
        if folder:
            host.assert_preview(self.target, self.data, self.points)
            dst = session.write_candidate(folder, self.data, self.ops)
            self.log("已导出静态候选、四视图和世界空间位移\n" + str(dst))


def show():
    global _current
    if cmds.window(_WINDOW, exists=True):
        cmds.showWindow(_WINDOW)
        return _WINDOW
    _current = Panel()
    return _current.build()
