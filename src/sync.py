from concurrent.futures import ThreadPoolExecutor

import core as c
import file_changes as fc
import journal
import network_info
import retention as retain
import routes
from link import Local, Remote, copy

LABEL = {"desktop": "台式机", "laptop": "笔记本"}


def size(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.1f} {u}"
        n /= 1024


def transfer(a, b, r, head, bases, send=None):
    meta = a.bundle_out(r, bases)
    if meta:
        try:
            copy(a, b, None, meta, progress=network_info.progress_callback(send, meta[1]))
        finally:
            a.clear_bundle()
        b.bundle_in(r, head)


def details(agent, r):
    try:
        return agent.repo_info(r)
    except Exception as e:
        return dict(error=str(e))


def latest_source(files, key):
    desktop = files["desktop"].get(key)
    laptop = files["laptop"].get(key)
    if not desktop or not laptop or desktop[2] == laptop[2]:
        return None
    return "desktop" if desktop[2] > laptop[2] else "laptop"


def copy_name(key, info):
    stem, ext = c.os.path.splitext(key)
    return stem + "（笔记本副本-" + info[0][:10] + "）" + ext


def filter_blocked(scans):
    blocked = set().union(*(set(v["blocked"]) for v in scans.values()))
    if blocked:

        def visible(key):
            parts = key.split("/")
            return not any("/".join(parts[:i]) in blocked for i in range(1, len(parts) + 1))

        for v in scans.values():
            v["files"] = {k: info for k, info in v["files"].items() if visible(k)}
            v["dirs"] = [k for k in v["dirs"] if visible(k)]
    return sorted(blocked)


class Session:
    def __init__(self, note):
        self.note = note
        self.progress = None
        self.route = ""
        self.nodes = {c.SIDE: Local()}
        self.errors = []

    def __enter__(self):
        self.guard = c.lock()
        self.note("正在选择到" + LABEL[c.OTHER] + "的 SSH 线路")
        try:
            self.nodes[c.OTHER], self.route = routes.connect(Remote, self.note)
        except RuntimeError:
            self.guard.close()
            raise
        except Exception as e:
            self.errors.append("仅本机 Git 可用 · " + str(e)[:300])
        self.hub = "desktop" if "desktop" in self.nodes else "laptop"
        return self

    def __exit__(self, *args):
        try:
            if c.OTHER in self.nodes:
                self.nodes[c.OTHER].stop()
        finally:
            self.guard.close()

    def scan(self, mode, selection, allow_keys=False, fetch_remote=True):
        nodes = self.nodes
        plan = dict(
            git={},
            files={},
            ops=[],
            conf=[],
            equal={},
            deleted=[],
            dirs=[],
            errors=self.errors[:],
            online=len(nodes) == 2,
            mode=mode,
            selected=selection,
        )
        from folder_roots import reconcile, root_key

        by_side = [set(node.folders()) for node in nodes.values()]
        if (
            mode != "git"
            and len(by_side) == 2
            and any(root_key(k) for k in by_side[0] ^ by_side[1])
        ):
            reconcile(nodes)
            by_side = [set(node.folders()) for node in nodes.values()]
        folders = set().union(*by_side)
        plan["folders"] = sorted(folders)
        if selection:
            folders = {
                key
                for key in selection
                if key.split("/")[0] in folders
                and ("/" not in key or key.split("/")[0] not in c.REPOS)
            }
            for key in set(selection) - folders:
                plan["errors"].append("目录已不可用 · " + key)
        if mode != "files":
            repos = [r for r in c.REPOS if r in folders]
            if mode == "git" and not repos:
                plan["errors"].append("当前范围内没有 Git 仓库，请更改目录或同步模式。")

            def fetch(r):
                try:
                    return nodes[self.hub].repo_info(r, fetch_remote)
                except Exception as e:
                    return dict(error=str(e))

            self.note(
                "核对远端 main 分支和本地修改" if fetch_remote else "核对两端现有 Git 版本和修改"
            )
            with ThreadPoolExecutor(4 if self.hub == c.SIDE else 1) as pool:
                jobs = {r: pool.submit(fetch, r) for r in repos}
                for i, r in enumerate(repos):
                    self.note(f"检查仓库 {i + 1}/{len(repos)} · {r}")
                    row = {self.hub: jobs[r].result()}
                    for side, node in nodes.items():
                        if side != self.hub:
                            row[side] = details(node, r)
                    plan["git"][r] = row
            for r, row in plan["git"].items():
                for side, x in row.items():
                    if x.get("error") or x.get("err"):
                        plan["errors"].append(
                            r + " · " + LABEL[side] + " · " + (x.get("error") or x["err"])
                        )
                    if x.get("head") and allow_keys and c.CONFIG.get("allow_private_keys") is True:
                        x["keys"] = nodes[side].special_files(r)
                        if x["keys"] and not any(n.private(r) for n in nodes.values()):
                            x["keys"] = {}
                            plan["errors"].append(r + " · 无法确认私有状态，已跳过密钥")
        if mode != "git" and len(nodes) == 2:
            self.note("比对文件内容 · 首次计算 SHA-256 需要一点时间")
            keeps = nodes["desktop"].get_rules()
            with ThreadPoolExecutor(2) as pool:
                jobs = {
                    side: pool.submit(
                        n.file_scan, list(folders), retain.watch(keeps, side), not selection
                    )
                    for side, n in nodes.items()
                }
                scans = {side: j.result() for side, j in jobs.items()}
            plan["blocked"] = filter_blocked(scans)
            plan["tree"] = sorted(set().union(*(v["dirs"] for v in scans.values())))
            retain.protect(nodes, plan, scans, keeps)
            for key in folders:
                if "/" in key and key not in plan["tree"]:
                    plan["errors"].append("目录已不可用 · " + key)
            plan["linked"] = sorted(set().union(*(v["linked"] for v in scans.values())))
            for s, v in scans.items():
                plan["files"][s] = v["files"]
                plan["errors"] += v["errors"]
            base = nodes["desktop"].base_get()
            plan["base"] = base
            desktop, laptop = plan["files"]["desktop"], plan["files"]["laptop"]
            ops, conf, equal, deleted = c.diff_files(desktop, laptop, base)
            if any(v["errors"] for v in scans.values()):
                plan["errors"].append("有路径不可读，已暂停本次文件复制")
            else:
                line_only = [k for k in equal if desktop[k][0] != laptop[k][0]]
                plan.update(ops=ops, conf=conf, equal=equal, deleted=deleted, line_only=line_only)
                for s, t in [("desktop", "laptop"), ("laptop", "desktop")]:
                    plan["dirs"] += [
                        (k, t)
                        for k in sorted(set(scans[s]["dirs"]) - set(scans[t]["dirs"]))
                        if k not in base
                    ]
                fc.guard_deletions(plan, nodes, scans)
                fc.classify(plan, nodes)
        return plan

    def git_sync(self, r, row):
        hub = self.nodes[self.hub]
        if all(
            x.get("head")
            and x["head"] == row[self.hub].get("ref")
            and not any(x.get(t) for t in ("changes", "rules", "keys", "error", "err"))
            for x in row.values()
        ):
            return row[self.hub]["ref"][:8]
        other = next((s for s in self.nodes if s != self.hub), None)
        for s, x in row.items():
            if x.get("error") or x.get("err"):
                raise ValueError("预览中有错误，已跳过")
            if x.get("missing"):
                continue
            cur = self.nodes[s].repo_info(r)
            if any(cur.get(k) != x.get(k) for k in ("head", "ref", "changes", "rules")):
                raise ValueError("文件或分支已改变，请重新扫描")
        keys = {k for x in row.values() for k in x.get("keys", {})}
        if keys and not any(n.private(r) for n in self.nodes.values()):
            raise ValueError("未确认私有仓库")
        for s, x in list(row.items()):
            if x.get("missing"):
                self.nodes[s].ensure_repo(r)
                row[s] = self.nodes[s].repo_info(r)
        ref = row[self.hub]["ref"]
        original = row[self.hub]["head"]
        heads = {
            s: self.nodes[s].commit_files(r, x["changes"], False, x.get("keys"))
            for s, x in row.items()
        }
        head = hub.combine(r, ref) if heads[self.hub] != ref else ref
        if other:
            peer = self.nodes[other]
            peerhead = heads[other]
            if not hub.is_ancestor(r, peerhead):
                transfer(peer, hub, r, peerhead, [original, row[other]["ref"], ref], self.progress)
                head = hub.combine(r, peerhead)
        # Add a single common block only after the two source trees have merged.
        remaining = hub.repo_info(r)["changes"]
        if remaining:
            raise ValueError("出现新的修改，请重新扫描")
        head = hub.commit_files(r, {}, True)
        if keys and not any(n.private(r) for n in self.nodes.values()):
            raise ValueError("仓库权限已变化")
        hub.push(r, ref, list(keys))
        if other:
            if peerhead != head:
                transfer(hub, peer, r, head, [peerhead], self.progress)
                peer.combine(r, head, True)
            if row[other]["ref"] != head:
                peer.track_ref(r, row[other]["ref"], head)
        return head[:8]

    def resolve(self, plan, choices):
        with journal.run("冲突与删除", self) as log:
            self.action_log = log
            return self._resolve(plan, choices, log)

    def _resolve(self, plan, choices, log):
        retain.check_plan(self.nodes, plan)
        if not choices:
            raise ValueError("请先选择处理方式")
        if len(self.nodes) != 2:
            raise ValueError("另一台电脑已离线，请重扫")
        db = self.nodes["desktop"]
        if db.base_get() != plan["base"]:
            raise ValueError("同步记录已改变，请重扫")
        files = plan["files"]
        failed = []
        result = []
        for key, method in choices.items():
            if key in plan["deleted"]:
                sides = [s for s in files if key in files[s]]
                if len(sides) != 1 or method not in ("restore", "remove"):
                    raise ValueError("删除选择已变化")
                info = files[sides[0]][key]
                if plan["base"].get(key) not in (info[0], c.comparable(info)):
                    raise ValueError("文件版本不匹配")
                continue
            if key not in plan["conf"] or method not in ("desktop", "laptop", "both", "latest"):
                raise ValueError("选择与本次扫描不一致")
            if method == "latest":
                continue
            if method == "both" and any(key not in v for v in files.values()):
                raise ValueError("需要两端都有文件才能保留两份")
            if method != "both" and key not in files[method]:
                raise ValueError("所选来源已缺失")
        for i, (key, method) in enumerate(choices.items(), 1):
            fc.checkpoint(self)
            self.note(f"处理冲突 {i}/{len(choices)} · {key}")
            action = {
                "restore": "恢复文件",
                "remove": "同步删除",
                "both": "保留两份",
                "latest": "按修改时间",
            }.get(method, "解决冲突")
            direction = ""
            try:
                updates = {}
                if method in ("restore", "remove"):
                    src = next(s for s in files if key in files[s])
                    dst = "laptop" if src == "desktop" else "desktop"
                    direction = LABEL[src] if method == "remove" else journal.TO[src]
                    self.nodes[dst].check_absent(key)
                    if method == "remove":
                        self.nodes[src].remove_synced(key, files[src][key])
                        db.base_remove(key)
                        result.append("✓ 已同步删除 · " + LABEL[src] + " · " + key)
                        log.add(action, key, direction)
                        journal.legacy(result[-1])
                        continue
                elif method == "both":
                    # Save the laptop version in both places before changing its original.
                    info = files["laptop"][key]
                    alias = copy_name(key, info)
                    direction = journal.TO["laptop"]
                    self.nodes["laptop"].duplicate(key, alias, info)
                    copy(
                        self.nodes["laptop"],
                        self.nodes["desktop"],
                        key,
                        info,
                        to_key=alias,
                        progress=network_info.progress_callback(self.progress, info[1]),
                    )
                    log.add("保存副本", alias, direction)
                    updates[alias] = c.comparable(info)
                    src = "desktop"
                elif method == "latest":
                    src = latest_source(files, key)
                    if not src:
                        log.add(action, key, "", "保留")
                        continue
                else:
                    src = method
                dst = "laptop" if src == "desktop" else "desktop"
                direction = journal.TO[src]
                info = files[src][key]
                received = copy(
                    self.nodes[src],
                    self.nodes[dst],
                    key,
                    info,
                    files[dst].get(key),
                    strict_time=method == "latest",
                    progress=network_info.progress_callback(self.progress, info[1]),
                )
                updates[key] = c.comparable(info)
                db.base_put(updates)
                fc.confirm_copies(self.nodes, {key: (src, info, received)})
                label = "保留两份" if method == "both" else "采用" + LABEL[src]
                if method == "restore":
                    label = "恢复至" + LABEL[dst]
                if method == "latest":
                    label = "按修改时间 · " + LABEL[src] + " → " + LABEL[dst]
                result.append("✓ " + label + " · " + key)
                log.add(action, key, direction)
                journal.legacy(result[-1])
            except Exception as e:
                log.add(action, key, direction, "失败")
                if isinstance(e, ConnectionError):
                    raise
                failed.append(key + " · " + str(e))
                journal.legacy("冲突未处理 · " + failed[-1])
        result.append(
            f"已处理 {len(result)} 项 · 其余保留 {len(plan['conf']) + len(plan['deleted']) - len(result)} 项"
        )
        return result, failed

    def apply(self, plan, allow_git):
        title = {"git": "Git 同步", "files": "文件同步"}.get(plan.get("mode"), "桌面同步")
        with journal.run(title, self) as log:
            self.action_log = log
            return self._apply(plan, allow_git, log)

    def _apply(self, plan, allow_git, log):
        retain.check_plan(self.nodes, plan)
        if plan.get("errors") and (plan.get("removals") or plan.get("moves")):
            raise ValueError("扫描有错误，已停止移动和删除，请重新扫描")
        if set(plan["git"]) and allow_git and plan["online"] != (len(self.nodes) == 2):
            raise ValueError("连接状态已变化，请重扫")
        if plan["files"] and len(self.nodes) != 2:
            raise ValueError("另一台电脑已离线，请稍后重试")
        result = []
        failed = []
        ok = 0
        skipped = set()
        if allow_git:
            for r, row in plan["git"].items():
                fc.checkpoint(self)
                self.note("同步仓库 · " + r)
                try:
                    h = self.git_sync(r, row)
                    result.append("✓ " + r + " · " + h)
                    log.git(r, row, h)
                except Exception as e:
                    failed.append(r + " · " + str(e))
                    skipped.add(r)
                    log.git(r, row)
                journal.legacy(result[-1] if r not in skipped else failed[-1])
        if plan["files"]:
            db = self.nodes["desktop"]
            if db.base_get() != plan["base"]:
                raise ValueError("同步记录已改变，请重扫")
            files = plan["files"]
            fc.checkpoint(self)
            db.base_put(plan["equal"])
            for key in plan["conf"]:
                log.add("文件冲突", key, "", "保留")
            for key in plan["deleted"]:
                log.add("单边删除", key, "", "保留")
            for key, side in plan["dirs"]:
                fc.checkpoint(self)
                if key.split("/")[0] in skipped:
                    log.add("创建目录", key, journal.FROM[side], "跳过")
                    continue
                try:
                    self.nodes[side].mkdir(key)
                    log.add("创建目录", key, journal.FROM[side])
                except Exception as e:
                    failed.append(key + " · " + str(e))
                    log.add("创建目录", key, journal.FROM[side], "失败")
            done = {}
            transfers = fc.transfers(plan)
            total = sum(files[s][k][1] for k, s in transfers)
            finished = 0
            rate = network_info.Rate()

            def progress(position, delta):
                fc.checkpoint(self)
                if self.progress:
                    self.progress(finished + position, total, rate.add(delta))

            try:
                for i, (key, side) in enumerate(plan["ops"]):
                    fc.checkpoint(self)
                    if key.split("/")[0] in skipped:
                        log.add("文件复制", key, journal.TO[side], "跳过")
                        continue
                    dst = "laptop" if side == "desktop" else "desktop"
                    info = files[side][key]
                    self.note(
                        f"传输 {i + 1}/{len(transfers)} · {LABEL[side]} → {LABEL[fc.PEER[side]]} · {key}"
                    )
                    try:
                        received = copy(
                            self.nodes[side],
                            self.nodes[dst],
                            key,
                            info,
                            files[dst].get(key),
                            progress=progress,
                        )
                        done[key] = (side, info, received)
                        ok += 1
                        if len(done) >= 40:
                            fc.record_copies(self.nodes, done)
                        log.add("文件复制", key, journal.TO[side])
                    except fc.StopRequested:
                        raise
                    except Exception as e:
                        log.add("文件复制", key, journal.TO[side], "失败")
                        if isinstance(e, ConnectionError):
                            raise
                        failed.append(key + " · " + str(e))
                    finally:
                        finished += info[1]
            finally:
                if done:
                    fc.record_copies(self.nodes, done)

        def send_update(old, new, side, src, dst):
            nonlocal finished, ok
            self.note(
                f"传输 {ok + 1}/{len(transfers)} · {LABEL[side]} → {LABEL[fc.PEER[side]]} · {new}"
            )
            self.nodes[side].verify_move(old, new, src)
            received = copy(
                self.nodes[side],
                self.nodes[fc.PEER[side]],
                new,
                src,
                strict_time=True,
                progress=progress,
                moved_from=(old, dst),
            )
            finished += src[1]
            ok += 1
            return received

        changes = fc.apply_changes(self, plan, log, failed, send_update)
        result.append(f"文件传输 {ok} 项 · 冲突保留 {len(plan['conf'])} 项" + changes)
        journal.legacy(result[-1])
        for e in failed:
            journal.legacy("未完成 · " + e)
        if failed:
            log.fail()
        if skipped:
            failed.append("出错仓库内的文件传输也已跳过，可单独选择「仅文件」")
        return result, failed
