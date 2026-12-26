"""译文添新版、网页版本目录的存取。

只做事务性取存和校验值核对：不决定哪条结论落笔，不生成网页，不判断内容。
程序成果（底本版、前后文、落笔记录、图的放法、网页版本）的种类与字段在登记处写，
存取用现成的 d_draft.writing。

网页版本放在书文件夹的 web/v0001/ 里，能重做，丢了不算丢书稿。发布一版的次序：
临时目录写好 → 记下“准备发布” → 改名成版号 → 记“已发布”。

版号跟着“制作号”走：调用者每开始一次新制作给一个新号，断了重来、重复提交沿用原号。
记录里同时记下本次自己的暂存目录名，中间任何一步断掉，recover_web 只认领这一份，
照记下的校验值认回同一版。对不上的半份什么都不动，由 discard_unfinished_web 隔离作废。

制作号存在“制作请求”里：每一次明确的新制作先添一版请求，记下制作号、
所用底本版本和制作依据的校验值，然后才准写暂存；重开后照保存的请求和已有的发布记录认回同一次，
不凭文件内容相同来猜。请求办到哪一步不另存，由它名下的网页版本记录现算。作废的号不再用，
重做要另开一次新制作。

先读的一版（制作依据里“范围”是“正文”）可以先不抄整页原图：清单照列、校验值照记，要看哪一页从书内原件取，
要带走时再由 fill_pages 抄齐。别的文件缺一样都算坏。同一本书同一刻只有一处在做网页（making）。
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from . import d_draft as d
from .registry import PROCESS_REGISTRY, WEB_ENTRY_FILE, is_safe_web_path
from .storage import ProcessSessionLock, _is_pid_alive

WEB_DIRNAME = "web"
TEXT_ONLY, WHOLE = "正文", "完整"  # 一版网页的范围：先读的正文，或者连同办齐的附项
_PAGE_FILE = re.compile(r"pages/page-(\d{4,})\.png")
MAKER_LOCK = "web_maker"
MAKER_WAIT_SECONDS = 60.0
ROOM_FLOOR = 1024 ** 3  # 写完以后盘上至少还要剩这么多；要写的十分之一更大就用那个
_STAGING_RE = re.compile(r"\.staging-(\d+)-[0-9a-f]+")
_VERSION_RE = re.compile(r"v(\d{4,})")
_QUARANTINE_PREFIX = ".quarantine-"


class StaleTranslationError(RuntimeError):
    """要改的那一版已经不是当前采用的译稿。"""


class WebStoreError(RuntimeError):
    """网页版本目录和记录对不上，或给的目录不是本书暂存的。"""


class WebBusy(WebStoreError):
    """另一个窗口正在做这本书的网页，等了一阵还没有做完。"""


class WebNoRoom(WebStoreError):
    """盘上的地方不够再写一版。"""


# --- 同一刻只有一处在做 ---


@contextmanager
def making(store: Any, *, wait: float = MAKER_WAIT_SECONDS) -> Iterator[None]:
    """制作权。拿着它才准存请求、写暂存、发布；后来的等前一个做完再看，多半已经不用做了。进程没了系统自己放。"""
    lock, until = ProcessSessionLock(Path(store.locks_dir), MAKER_LOCK), time.monotonic() + wait
    while True:
        try:
            lock.acquire()
            break
        except OSError:
            if time.monotonic() >= until:
                raise WebBusy("另一个窗口正在做这本书的网页，还没有做完。等它做完再来，这里什么都没有动") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.release()


def being_made(store: Any) -> bool:
    return ProcessSessionLock.is_token_alive(Path(store.locks_dir), MAKER_LOCK)


# --- 地方够不够 ---


def check_room(store: Any, size: int) -> None:
    """要写 size 这么多字节，先看盘上够不够：写完还要剩 1 GiB，或者这么多的十分之一，取大的。"""
    need = size + max(ROOM_FLOOR, size // 10)
    free = shutil.disk_usage(store.book_dir).free
    if free < need:
        raise WebNoRoom(f"放书的盘上还剩 {free / 1e9:.1f} GB，这一版要写 {size / 1e6:.0f} MB，写完剩下的不够稳当，"
                        f"至少要有 {need / 1e9:.1f} GB 才做。没有动任何文件，旧版照样能看")


def _is_full(exc: OSError) -> bool:
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (112, 39)


# --- 译文新版 ---


def save_revised_translation(writer: d.Writer, *, segment_id: str, base_version_id: int, translation: str) -> int:
    """落笔后的译文：同一种类、同一格式添一版，原回件报的新名字留着。和落笔记录在同一事务里存。"""
    if not isinstance(translation, str) or not translation.strip():
        raise ValueError(f"段 {segment_id!r} 的译文不能为空")
    store, conn = writer.store, writer.conn
    base = store.get_adopted_artifact(segment_id, artifact_kind="translation")
    if base is None or base.version_id != base_version_id:
        raise StaleTranslationError(f"段 {segment_id!r} 当前采用的译稿已不是版本 {base_version_id}")
    content = {**base.content, "translation": translation}
    assert set(content) == set(PROCESS_REGISTRY.get("translate").required_entry_fields)
    version_id = store.append_artifact_version_in_tx(
        conn, artifact_id=segment_id, artifact_kind="translation", content=content,
        basis_versions=base.basis_versions,
    )
    store.set_adopted_version_in_tx(
        conn, artifact_kind="translation", artifact_id=segment_id, version_id=version_id, reason="apply_review"
    )
    return version_id


# --- 网页版本目录 ---


def web_dir(store: Any) -> Path:
    return Path(store.book_dir) / WEB_DIRNAME


def _digests(folder: Path) -> dict[str, str]:
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


# --- 一版的范围和好坏 ---


def scope_of(store: Any, production_id: str) -> str:
    """这一次制作做的是正文还是完整的。早先出的都是完整的。"""
    rec = store.get_adopted_artifact(production_id, artifact_kind="web_basis")
    return WHOLE if rec is None else rec.content["basis"].get("范围", WHOLE)


def _in_book(store: Any, record: dict[str, Any]) -> dict[str, str]:
    """先读的一版里准许不另抄的原页图：路径 → 书内哪一份原件。"""
    if scope_of(store, record["production_id"]) != TEXT_ONLY:
        return {}
    by_number = {p["source_page_no"]: p["page_image_original_id"] for p in d.manifest_pages(store)}
    return {path: by_number[int(m[1])] for path in record["files"]
            if (m := _PAGE_FILE.fullmatch(path)) and int(m[1]) in by_number}


_hashed: dict[str, tuple[int, int, str]] = {}  # 看过的文件 → 大小、改动时刻、校验值；只给“看一眼”用


def _glance(folder: Path) -> dict[str, str]:
    """和 _digests 一样，只是大小和改动时刻都没变的不重读。决定复用、发布、带走的时候不用它。"""
    out = {}
    for p in sorted(folder.rglob("*")):
        if not p.is_file():
            continue
        key, stat = str(p), p.stat()
        if _hashed.get(key, ())[:2] != (stat.st_size, stat.st_mtime_ns):
            if len(_hashed) > 20_000:
                _hashed.clear()
            _hashed[key] = (stat.st_size, stat.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        out[p.relative_to(folder).as_posix()] = _hashed[key][2]
    return out


def _wrong_files(store: Any, record: dict[str, Any], folder: Path, *, glance: bool = False) -> list[str]:
    """文件夹里和记录对不上的文件：少了、多了、字节变了。先读版没抄的原页图，书内原件还是那一张就不算少。"""
    have, want = (_glance if glance else _digests)(folder), record["files"]
    wrong = sorted(k for k in have.keys() | want.keys() if have.get(k) != want.get(k))
    if wrong and (spare := _in_book(store, record)):
        known = {r.original_id: r.sha256 for r in store.list_originals()}
        wrong = [k for k in wrong if k in have or known.get(spare.get(k, "")) != want[k]]
    return wrong


GONE, NO_ENTRY, DAMAGED = "目录丢了", "入口丢了", "资源坏了"


def fault_of(store: Any, record: dict[str, Any], *, glance: bool = False) -> tuple[str, list[str]] | None:
    """已发布的一版坏在哪里：（哪一种，是哪几个文件）；好好的交回空。一个字节也不动它。"""
    folder = web_dir(store) / record["web_version"]
    if not folder.is_dir():
        return GONE, []
    if not (folder / WEB_ENTRY_FILE).is_file():
        return NO_ENTRY, [WEB_ENTRY_FILE]
    wrong = _wrong_files(store, record, folder, glance=glance)
    return (DAMAGED, wrong) if wrong else None


def half_fault(store: Any, record: dict[str, Any]) -> str:
    """发布到一半的那一份认不认得回来；认得回来交回空串，认不回来说是哪样不对。"""
    target, staging = web_dir(store) / record["web_version"], web_dir(store) / record["staging"]
    if target.exists() and staging.exists():
        return "暂存和目标两份同时在，分不清是哪一份"
    folder = target if target.exists() else staging
    if not folder.exists():
        return "这半份的文件不见了"
    wrong = _wrong_files(store, record, folder)
    return f"这半份的 {'、'.join(wrong[:5])} 和当时记下的不一样" if wrong else ""


def read_web_file(store: Any, record: dict[str, Any], path: str) -> bytes:
    """取一版里的一个文件，照记下的校验值核过。先读版没抄的原页图从书内原件取。读不到的照系统的错报。"""
    if path not in record["files"]:
        raise WebStoreError(f"网页 {record['web_version']} 里没有 {path}")
    target = web_dir(store) / record["web_version"] / path
    spare = None if target.is_file() else _in_book(store, record).get(path)
    data = target.read_bytes() if spare is None else store.read_original_bytes(spare)
    if hashlib.sha256(data).hexdigest() != record["files"][path]:
        raise WebStoreError(f"网页 {record['web_version']} 的 {path} 和发布时记下的不一样")
    return data


def pages_in_book(store: Any, record: dict[str, Any]) -> dict[str, tuple[str, int]]:
    """先读的一版里还没有另抄、要从书内原件取的原页图：路径 → （哪一份原件，多大）。完整的一版总是空的。"""
    folder, sizes = web_dir(store) / record["web_version"], {r.original_id: r.size_bytes for r in store.list_originals()}
    return {path: (original, sizes[original]) for path, original in _in_book(store, record).items() if not (folder / path).exists()}


def fill_pages(store: Any, web_version: str) -> int:
    """要带走、要在外面打开时，把先读版还没抄的原页图抄齐；交回抄了几张。已经在的一个字节不动。"""
    with making(store):
        return _fill(store, web_version)


def _fill(store: Any, web_version: str) -> int:
    record = _records(store).get(web_version)
    if record is None or record["state"] != REQUEST_PUBLISHED:
        raise WebStoreError(f"没有出过 {web_version} 这一版")
    folder, left = web_dir(store) / web_version, pages_in_book(store, record)
    if not left:
        return 0
    if fault := fault_of(store, record):
        raise WebStoreError(f"网页 {web_version} {fault[0]}，没有往里添东西")
    check_room(store, sum(size for _, size in left.values()))
    for path in left:
        data, target = read_web_file(store, record, path), folder / path
        target.parent.mkdir(exist_ok=True)
        # 先写在旁边，再改名就位：断在半路，这一张仍旧算没抄，不会留半张冒充
        temp = web_dir(store) / f".page-{record['files'][path][:32]}"  # 名字认内容：断过的，下回接着写同一个
        try:
            _write(temp, data)
            os.replace(temp, target)
        except OSError as exc:
            temp.unlink(missing_ok=True)
            if _is_full(exc):
                raise WebNoRoom("盘满了，原页图没有抄齐。已经抄好的留着，腾出地方再来就接着抄") from exc
            raise
    if wrong := _wrong_files(store, {**record, "production_id": ""}, folder):  # 抄齐以后一张也不许少
        raise WebStoreError(f"网页 {web_version} 抄齐以后仍和记录对不上：{'、'.join(wrong)}")
    return len(left)


def _write(path: Path, data: bytes) -> None:
    with path.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _check_files(actual: dict[str, str], expected: dict[str, str] | None) -> None:
    if expected is None:
        return
    changed = sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))
    if changed:
        raise WebStoreError(f"核对后的网页文件缺失或有变，没有发布：{', '.join(changed)}")


def _stage_tag(store: Any, pid: str, nonce: str) -> str:
    """本书自己生成的目录名标识，避免只凭前缀和已退出的进程号清理别人的目录。"""
    book_id = store.get_book_meta()["book_id"]
    return hashlib.sha256(f"{book_id}/{pid}/{nonce}".encode("utf-8")).hexdigest()[:16]


def _own_stage(store: Any, path: Path) -> bool:
    match = re.fullmatch(r"\.staging-([1-9][0-9]{0,9})-([0-9a-f]{16})([0-9a-f]{16})", path.name)
    return bool(match and not path.is_symlink() and not path.is_junction()
                and match[3] == _stage_tag(store, match[1], match[2]))


def _name_clashes(names: Any) -> list[tuple[str, str]]:
    """在 Windows 上会落成同一个文件或目录的名字：只差大小写，或一个既当文件又当目录。"""
    seen: dict[str, tuple[str, bool]] = {}
    clashes = []
    for name in names:
        parts = name.split("/")
        for depth in range(1, len(parts) + 1):
            prefix, is_file = "/".join(parts[:depth]), depth == len(parts)
            other, other_is_file = seen.setdefault(prefix.casefold(), (prefix, is_file))
            if other != prefix or other_is_file != is_file:
                clashes.append((other, name))
    return clashes


def stage_web(store: Any, files: dict[str, bytes]) -> Path:
    """把一版网页写进临时目录并落盘，交回这个目录；核对过了再交给 publish_web。"""
    bad = [name for name in files if not is_safe_web_path(name)]
    if bad:
        raise WebStoreError(f"网页文件路径非法：{bad}")
    if WEB_ENTRY_FILE not in files:
        raise WebStoreError(f"一版网页必须有 {WEB_ENTRY_FILE}")
    clashes = _name_clashes(files)
    if clashes:
        raise WebStoreError(f"网页文件名在本机系统上会互相覆盖：{clashes}")
    pid, nonce = str(os.getpid()), uuid.uuid4().hex[:16]
    check_room(store, sum(map(len, files.values())))
    staged = web_dir(store) / f".staging-{pid}-{nonce}{_stage_tag(store, pid, nonce)}"
    staged.mkdir(parents=True)
    try:
        for name, data in files.items():
            path = staged / name
            path.parent.mkdir(parents=True, exist_ok=True)
            _write(path, data)
    except OSError as exc:
        shutil.rmtree(staged, ignore_errors=True)  # 刚刚自己写的这一份，还没有谁认领
        if _is_full(exc):
            raise WebNoRoom("写到一半盘满了，这一版没有做成，写了一半的已经清掉；旧版照样能看。腾出地方再来") from exc
        raise
    return staged


@contextmanager
def trying(store: Any, files: dict[str, bytes]) -> Iterator[Path]:
    """拼出来只为核对的一份：不带请求，发布不出去，核完就删。"""
    staged = stage_web(store, files)
    try:
        yield staged
    finally:
        shutil.rmtree(staged, ignore_errors=True)


def _records(store: Any) -> dict[str, dict[str, Any]]:
    return d.adopted(store, "web_version")


def _mark(store: Any, record: dict[str, Any], state: str, reason: str) -> None:
    with d.writing(store) as w:
        w.save("web_version", record["web_version"], {**record, "state": state}, reason)


def _finish(
    store: Any,
    record: dict[str, Any],
    fault_hook: Callable[[str], None] | None,
    staged: Path | None = None,
) -> None:
    """改名成版号并记“已发布”；目录已经改过名的只补记录。

    只从记录指着的那份暂存改名（staged 只给已发布版本整目录丢失后放回去用）。
    校验值和记下的不一样就停，什么都不动。
    """
    name = record["web_version"]
    target = web_dir(store) / name
    problem = f"网页版本 {name} 的内容和发布时记下的不一样，没有动任何文件"
    if record["state"] == "准备发布":
        problem += f"；要放弃这半份，调用 discard_unfinished_web 把 {name} 隔离作废后另出一版"
    source = staged or web_dir(store) / record["staging"]
    if record["state"] == "准备发布" and target.exists() and source.exists():
        raise WebStoreError(f"网页版本 {name} 的暂存和目标同时存在，无法辨别归属，没有动任何文件；"
                            f"请检查后调用 discard_unfinished_web 把 {name} 两份一同隔离")
    if not target.exists():
        if not source.is_dir() or _wrong_files(store, record, source):
            raise WebStoreError(problem)
        try:
            os.rename(source, target)
        except FileNotFoundError:
            pass  # 另一个进程刚替这一版改了名，下面照校验值认
    if not target.is_dir() or _wrong_files(store, record, target):
        raise WebStoreError(problem)
    if fault_hook is not None:
        fault_hook("web_renamed")
    _mark(store, record, "已发布", "web_published")
    if fault_hook is not None:
        fault_hook("web_published")


def _same_content(record: dict[str, Any], content: dict[str, Any]) -> bool:
    return all(record[key] == value for key, value in content.items())


def recover_web(store: Any, *, keep: Path | None = None) -> list[str]:
    """收拾没发布完的版本和已退出进程留下的临时目录；交回这次认回的版号。

    每个没发布完的版本只认领它自己记下的那份暂存。有认不回的半份，别的照收拾完再报错。
    keep 是调用者手上还要用的暂存目录，清理时不碰它。
    """
    root = web_dir(store)
    recovered, broken = [], []
    for name, record in sorted(_records(store).items()):
        if record["state"] != "准备发布":
            continue
        if not (root / name).exists() and not (root / record["staging"]).exists():
            # 两处都没了：这一版认不回来，重做时另给版号
            _mark(store, record, "作废", "web_staging_lost")
            continue
        try:
            _finish(store, record, None)
        except WebStoreError as error:
            broken.append(str(error))
            continue
        recovered.append(name)
    clear_dead_stages(store, keep=keep)
    if broken:
        raise WebStoreError("；".join(broken))
    return recovered


def clear_dead_stages(store: Any, *, keep: Path | None = None) -> None:
    """强关留下、没有哪条记录认领的暂存：是本书自己的、写它的进程已经退出的，挪到书夹里隔开，不留在 web 里冒充。"""
    root = web_dir(store)
    spoken_for = {r["staging"] for r in _records(store).values()}
    for path in list(root.iterdir()) if root.is_dir() else []:
        match = _STAGING_RE.fullmatch(path.name)
        if (match and path != keep and path.name not in spoken_for and path.is_dir()
                and _own_stage(store, path) and not _is_pid_alive(int(match.group(1)))):
            # 强关在记“准备发布”以前：保留目录原名和所有字节，不凭名字递归删除。
            aside = root.parent / f"{_QUARANTINE_PREFIX}web{path.name}"
            if not aside.exists():
                os.rename(path, aside)


def discard_unfinished_web(store: Any, web_version: str) -> list[Path]:
    """放弃一版认不回的半份：它的目录和暂存改名隔离（不删），记录记“作废”。交回隔离后的目录。"""
    record = _records(store).get(web_version)
    if record is None or record["state"] != "准备发布":
        raise WebStoreError(f"只有没发布完的版本能作废：{web_version!r}")
    root = web_dir(store)
    tag = uuid.uuid4().hex[:10]
    moved = []
    # 先挪暂存、再挪版本目录、最后记账：中途断了，记录仍在，重做一次即可
    for path, label in ((root / record["staging"], "staging"), (root / web_version, "target")):
        if path.exists():
            aside = root / f"{_QUARANTINE_PREFIX}{web_version}-{tag}-{label}"
            os.rename(path, aside)
            moved.append(aside)
    _mark(store, record, "作废", "web_discarded")
    return moved


def publish_web(
    store: Any,
    staged: Path,
    *,
    production_id: str,
    snapshot_version_id: int,
    segments: dict[str, dict[str, Any]],
    figures: dict[str, str],
    fault_hook: Callable[[str], None] | None = None,
    expected_digests: dict[str, str] | None = None,
    in_book: dict[str, str] | None = None,
) -> str:
    """把暂存目录发布成版号，交回版号。in_book 是先读版没有另抄的原页图：路径 → 校验值，照样列进清单。

    production_id 是本次制作的号：新号另出下一版（内容一样也另出），旧版留着；
    同一个号再交上来（断了重来、重复提交）只交回原来那一版。调用者要在第一次提交前
    把号存到重开后取得回的地方。
    """
    staged = Path(staged)
    root = web_dir(store)
    if staged.parent != root or not _STAGING_RE.fullmatch(staged.name) or not staged.is_dir():
        raise WebStoreError(f"只能发布本书 {WEB_DIRNAME} 目录里暂存的网页：{staged.name}")
    if not isinstance(production_id, str) or not production_id.strip():
        raise WebStoreError("发布网页必须给出制作号 production_id")
    content = {
        "snapshot_version_id": snapshot_version_id,
        "segments": segments,
        "figures": figures,
        "files": {**(in_book or {}), **_digests(staged)},
    }

    _check_files(content["files"], expected_digests)
    recover_web(store, keep=staged)
    # 作废只释放版号所对应的半份，旧制作号不能换文件或换依据再用。
    history = [r for r in _records(store).values() if r["production_id"] == production_id]
    for prior in history:
        if not _same_content(prior, content):
            raise WebStoreError(f"制作号 {production_id!r} 已经出过 {prior['web_version']}，这次给的内容不一样；"
                                "要另出一版请换新的制作号")
    done = next(
        (r for r in history if r["state"] == "已发布"),
        None,
    )
    if done is not None:
        name = done["web_version"]
        if not (root / name).exists():
            _finish(store, done, fault_hook, staged)  # 整目录丢了，原样放回
        elif _wrong_files(store, done, root / name):
            raise WebStoreError(f"网页版本 {name} 的内容和发布时记下的不一样，没有动任何文件")
        if staged.exists() and _own_stage(store, staged):
            shutil.rmtree(staged)
        return name
    if not staged.is_dir():
        raise WebStoreError(f"暂存目录 {staged.name} 属于另一次制作，已经发布出去了")

    with d.writing(store) as w:
        used = [r["artifact_id"] for r in w.conn.execute(
            "SELECT artifact_id FROM adopted_versions WHERE artifact_kind = 'web_version'"
        )]
        used += [p.name for p in root.iterdir()]
        number = max((int(m.group(1)) for m in map(_VERSION_RE.fullmatch, used) if m), default=0) + 1
        record = {
            "web_version": f"v{number:04d}", "state": "准备发布",
            "production_id": production_id, "staging": staged.name, **content,
        }
        w.save("web_version", record["web_version"], record, "web_prepared")
    if fault_hook is not None:
        fault_hook("web_prepared")
    _finish(store, record, fault_hook)
    return record["web_version"]


# --- 制作请求 ---

WEB_REQUEST_ID = d.BOOK_ID
# 一次制作办到哪一步：没有自己的网页版本记录是“未制完”，有了就跟着那条记录走
REQUEST_UNFINISHED = "未制完"
REQUEST_PREPARED, REQUEST_PUBLISHED, REQUEST_VOID = "准备发布", "已发布", "作废"


class WebRequestError(WebStoreError):
    """制作请求对不上：上一次还没制完、依据变了、号已作废，或者手上的不是当前这一次。"""


def production_digest(basis: Any) -> str:
    """制作依据的校验值：键排好序、紧凑写成 JSON 再取 SHA-256，所以同一份依据在哪里算都一样。

    依据里只许对象（键是字符串）、列表、字符串、整数、有限小数、布尔和空。
    """

    def check(value: Any, where: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise WebRequestError(f"制作依据 {where} 的键必须为字符串：{key!r}")
                check(item, f"{where}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                check(item, f"{where}[{index}]")
        elif isinstance(value, float):
            if value != value or value in (float("inf"), float("-inf")):
                raise WebRequestError(f"制作依据 {where} 不是有限的数")
        elif value is not None and not isinstance(value, (str, int, bool)):
            raise WebRequestError(f"制作依据 {where} 的类型不能复算：{type(value).__name__}")

    try:
        check(basis, "依据")
        text = json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    except (RecursionError, TypeError, ValueError) as error:  # 自己套自己、写不成 UTF-8、大得写不出的数
        raise WebRequestError(f"制作依据不能复算：{type(error).__name__}") from error


# --- 现在用哪一版 ---

WEB_CURRENT = "web_current"


def check_current(content: dict[str, Any]) -> None:
    if not all(isinstance(content[k], str) and _VERSION_RE.fullmatch(content[k]) for k in ("web_version", "after")):
        raise ValueError("web_current 要写明用哪一版、当时最新出到哪一版")


def point_to(store: Any, web_version: str) -> None:
    """改回了从前的依据，那一版又还好好的：把“现在用的”指回去，不另做一份。以后再出新的，这一指自然作罢。"""
    with d.writing(store) as w:
        done = sorted((r for r in _records(store).values() if r["state"] == REQUEST_PUBLISHED),
                      key=lambda r: int(r["web_version"][1:]))
        content = {"web_version": web_version, "after": done[-1]["web_version"]}
        if web_version != current_version(store, done):
            w.save(WEB_CURRENT, d.BOOK_ID, content, "web_reused")


def pointed(store: Any) -> str | None:
    """只在明确指向非最新一版时返回该指针。"""
    content = d.adopted(store, WEB_CURRENT).get(d.BOOK_ID)
    if content is None:
        return None
    newest = max((name for name, r in _records(store).items() if r["state"] == REQUEST_PUBLISHED),
                 key=lambda name: int(name[1:]), default="")
    return content["web_version"] if content["after"] == newest != content["web_version"] else None


def current_version(store: Any, published: list[dict[str, Any]]) -> str | None:
    """从最新出的一版倒查，遇到明确指针或正常出版即止。另补的历史版本只接替当时正在看的原版。"""
    if not published:
        return None
    content = d.adopted(store, WEB_CURRENT).get(d.BOOK_ID)
    repairs = []
    current = None
    for record in reversed(published):
        name = record["web_version"]
        if content and name == content["after"]:
            current = content["web_version"]
            break
        saved = store.get_adopted_artifact(record["production_id"], artifact_kind="web_basis")
        origin = saved and saved.content["basis"].get("恢复自")
        if not origin:
            current = name
            break
        repairs.append((origin["web_version"], name))
    for old, new in reversed(repairs):
        if current == old:
            current = new
    return current


def web_requests(store: Any) -> list[dict[str, Any]]:
    """历次制作请求，照先后。"""
    return [v.content for v in store.list_artifact_versions(WEB_REQUEST_ID, artifact_kind="web_request")]


def current_web_request(store: Any) -> dict[str, Any] | None:
    """最近一次制作请求；还没有过就交回 None。"""
    record = store.get_adopted_artifact(WEB_REQUEST_ID, artifact_kind="web_request")
    return None if record is None else record.content


def web_request_state(store: Any, request: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """这一次制作办到哪一步，连同它名下的网页版本记录。照记录现算，不另存。"""
    mine = [r for _, r in sorted(_records(store).items()) if r["production_id"] == request["production_id"]]
    for state in (REQUEST_PUBLISHED, REQUEST_PREPARED, REQUEST_VOID):
        for record in mine:
            if record["state"] == state:
                return state, record
    return REQUEST_UNFINISHED, None


def back_to_request(store: Any, production_id: str) -> None:
    """刚开头、一份文件也没留下的那一次不要了，当前这一次回到早已出好的 production_id。记录都留着，那个号不再用。"""
    with d.writing(store) as w:
        last = current_web_request(store)
        if last is None or web_request_state(store, last)[0] != REQUEST_UNFINISHED:
            raise WebRequestError("只有刚开头、还没有留下文件的那一次能这样放下")
        good = next(v for v in store.list_artifact_versions(WEB_REQUEST_ID, artifact_kind="web_request") if v.content["production_id"] == production_id)
        store.set_adopted_version_in_tx(w.conn, artifact_kind="web_request", artifact_id=WEB_REQUEST_ID, version_id=good.version_id, reason="web_reused")


def begin_web_request(store: Any, *, snapshot_version_id: int, input_digest: str,
                      full_basis: dict[str, Any] | None = None, instead_of: str | None = None) -> dict[str, Any]:
    """明确的新制作：添一版请求，给一个书内没用过的制作号。要在写暂存以前调。

    full_basis 是这一次的完整依据，和请求一起生效；以后旧版丢了、要退回去，都照它。

    上一次还没制完（未制完、准备发布）的不另开，请调用者先继续那一次。instead_of 点名的那一次除外：它一份文件也没记下，
    书上的事实没变，只是程序换了新版、拼法不同，由调用者核过以后换成这一次。
    """
    with d.writing(store) as w:
        last = current_web_request(store)
        if last is not None:
            state, _ = web_request_state(store, last)
            if state == REQUEST_PREPARED or (state == REQUEST_UNFINISHED and last["production_id"] != instead_of):
                raise WebRequestError(
                    f"上一次制作 {last['production_id']} 还没有制完（{state}），请先继续那一次，不另开新的"
                )
        earlier = web_requests(store)
        used = {r["production_id"] for r in earlier} | {r["production_id"] for r in _records(store).values()}
        number = len(earlier) + 1
        while f"M{number:04d}" in used:
            number += 1
        request = {
            "production_id": f"M{number:04d}",
            "snapshot_version_id": snapshot_version_id,
            "input_digest": input_digest,
        }
        w.save("web_request", WEB_REQUEST_ID, request, "web_requested")
        if full_basis is not None:
            w.save("web_basis", request["production_id"], {"production_id": request["production_id"], **full_basis}, "web_requested")
    return request


def _held_request(
    store: Any,
    request: dict[str, Any],
    snapshot_version_id: int,
    input_digest: str,
    *,
    finished_keeps: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    """手上的请求必须就是库里当前这一次，号没作废，依据没变；交回它办到哪一步。

    finished_keeps：已经发布的那一次只是取回原版时，不因为后来依据有变就拦；要再写、再发布的照样核依据。
    """
    saved = current_web_request(store)
    if saved is None:
        raise WebRequestError("还没有保存制作请求，不能写暂存或发布")
    if request != saved:
        held = request.get("production_id") if isinstance(request, dict) else request
        raise WebRequestError(f"制作号 {held!r} 不是当前这一次制作（当前是 {saved['production_id']}）")
    state, record = web_request_state(store, saved)
    if state == REQUEST_VOID:
        raise WebRequestError(
            f"制作号 {saved['production_id']} 已经作废（{record['web_version']} 的半份丢了或已隔离），"
            "这个号不再用；要重做请另开一次新制作"
        )
    if record is not None and record["snapshot_version_id"] != saved["snapshot_version_id"]:
        raise WebRequestError(
            f"网页版本 {record['web_version']} 记的底本版本和制作 {saved['production_id']} 的请求不一样，不认"
        )
    changed = [
        name
        for name, key, now in (
            ("底本版本", "snapshot_version_id", snapshot_version_id),
            ("制作依据", "input_digest", input_digest),
        )
        if type(now) is not type(saved[key]) or saved[key] != now
    ]
    if changed and not (finished_keeps and state == REQUEST_PUBLISHED):
        raise WebRequestError(
            f"制作 {saved['production_id']} 的{'、'.join(changed)}和开始时保存的不一样，先停下，没有动任何文件"
        )
    return state, record


def resume_web_request(
    store: Any, *, snapshot_version_id: int, input_digest: str
) -> tuple[dict[str, Any], str]:
    """续办：交回当前这一次制作请求和它办到哪一步。没有请求、号已作废、没制完而依据变了，都停下说明。

    已经发布的那一次照样交回，不另开请求；依据后来变了要新出一版的，由调用者明确另开一次新制作。
    """
    request = current_web_request(store)
    if request is None:
        raise WebRequestError("还没有制作请求，没有可以继续的制作")
    state, _ = _held_request(store, request, snapshot_version_id, input_digest, finished_keeps=True)
    return request, state


def stage_requested_web(
    store: Any, request: dict[str, Any], files: dict[str, bytes], *, snapshot_version_id: int, input_digest: str
) -> Path:
    """请求保存过、还没有出过暂存，才准写暂存。已发布的那一版整目录丢了，准再写一份放回去。"""
    state, record = _held_request(store, request, snapshot_version_id, input_digest)
    lost = state == REQUEST_PUBLISHED and not (web_dir(store) / record["web_version"]).exists()
    if state != REQUEST_UNFINISHED and not lost:
        raise WebRequestError(
            f"制作 {request['production_id']} 已经有 {record['web_version']}（{state}），不再另写暂存；先认回这一版"
        )
    return stage_web(store, files)


def publish_requested_web(
    store: Any,
    staged: Path,
    request: dict[str, Any],
    *,
    snapshot_version_id: int,
    input_digest: str,
    segments: dict[str, dict[str, Any]],
    figures: dict[str, str],
    fault_hook: Callable[[str], None] | None = None,
    expected_digests: dict[str, str] | None = None,
    in_book: dict[str, str] | None = None,
) -> str:
    """照保存的请求发布：制作号和底本版本都取请求里的，不由调用者另给。同一次重交只得原版。

    这个号名下已经有过版本记录的，先照记录认回：认回了才往下交（只会得原版），
    半份丢了就此作废并拒绝，不给同一个号另开一版。手上这份暂存就是记录里那一份的
    （上次停在“准备发布”以后原样重交），认回后用已发布目录核文件，再核重交内容。
    """
    staged = Path(staged)
    state, record = _held_request(store, request, snapshot_version_id, input_digest)
    if state != REQUEST_UNFINISHED:
        _check_files(record["files"], expected_digests)
        recover_web(store, keep=staged)
        state, record = _held_request(store, request, snapshot_version_id, input_digest)
        if state != REQUEST_PUBLISHED:
            raise WebStoreError(f"网页版本 {record['web_version']} 没有认回来")
        root, name = web_dir(store), record["web_version"]
        if staged.parent == root and staged.name == record["staging"] and not staged.exists():
            if not (root / name).is_dir() or _wrong_files(store, record, root / name):
                raise WebStoreError(f"网页版本 {name} 的内容和发布时记下的不一样，没有动任何文件")
            if not _same_content(record, {
                "snapshot_version_id": snapshot_version_id, "segments": segments, "figures": figures,
            }):
                raise WebStoreError(f"制作号 {request['production_id']!r} 已经出过 {name}，这次给的内容不一样；要另出一版请换新的制作号")
            return name
    return publish_web(
        store, staged,
        production_id=request["production_id"], snapshot_version_id=request["snapshot_version_id"],
        segments=segments, figures=figures, fault_hook=fault_hook, expected_digests=expected_digests, in_book=in_book,
    )


def recover_requested_web(
    store: Any, request: dict[str, Any], *, snapshot_version_id: int, input_digest: str
) -> str | None:
    """重开后认回这一次制作：先核当下的依据，再照发布时记下的文件核。

    还没出过暂存的交回 None；记了“准备发布”的认回原版；已经发布的核过文件后交回原版号。
    认回途中发现两处都没了，这个号作废，报错。
    """
    state, record = _held_request(store, request, snapshot_version_id, input_digest, finished_keeps=True)
    if state == REQUEST_UNFINISHED:
        return None
    if state == REQUEST_PREPARED:
        recover_web(store)
        state, record = _held_request(store, request, snapshot_version_id, input_digest)
        if state != REQUEST_PUBLISHED:
            raise WebStoreError(f"网页版本 {record['web_version']} 没有认回来")
    name = record["web_version"]
    folder = web_dir(store) / name
    if not folder.is_dir() or _wrong_files(store, record, folder):
        raise WebStoreError(f"网页版本 {name} 的内容和发布时记下的不一样，没有动任何文件")
    return name
