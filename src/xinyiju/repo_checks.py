"""仓库自查：不该进仓的东西没有进来，文档都写明了状态。

只扫传入的仓库目录内部，绝不读取仓库外的任何文件夹。
- 规则三（代号 rule3_…）：仓库里没有本机绝对路径、私人书文件、真接口地址与钥匙（含 .env）、服务端的批次和文件编号、符号链接逃逸，
  文件之间的相对链接（含图片）不断。钥匙和编号连文件名一起查；样本里要放的，那一串里写上假标记 NOTREAL。压缩包内部和提交说明这里不查。
- 规则四（代号 rule4_…）：每份 Markdown 文件在标题下第一句写状态（现行、已结案、被哪份取代等）。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RepoViolation:
    rule: str  # "rule3_local_path" | "rule3_private_book" | "rule3_real_endpoint_or_key" | "rule3_broken_link" | "rule4_missing_status"
    rel_path: str
    line_no: int | None
    message: str


_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".venv", "venv", ".locks"})
_PRIVATE_BOOK_EXTS = frozenset({".pdf", ".epub", ".mobi", ".azw3", ".djvu", ".docx"})
# 测试用的五页原件（仅此固定校验值放行，其余 PDF 一律拦下）
_ALLOWED_PUBLIC_FIXTURE_PDF_SHA256 = frozenset(
    {"c5e01ba8fa4d1716151ef2409ca7c078e986ba721d4a128a1c90ae518957bfc9"}
)
_TEXT_EXTS = frozenset(
    {
        ".py",
        ".cs",
        ".css",
        ".manifest",
        ".svg",
        ".md",
        ".txt",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".ini",
        ".cfg",
        ".ps1",
        ".sh",
        ".bat",
        ".cmd",
        ".gitignore",
        ".env",
        ".csv",
        ".xml",
        ".html",
        ".js",
        ".ts",
        ".sql",
    }
)

# 构造检测模式时避免在源码中出现真路径、真接口或真钥匙字面量
_WIN_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_/:])[A-Za-z]:(?:\\|/(?!/))[^\s\"'`<>|]+")
_FILE_URL_ABS_RE = re.compile(r"file://" + r"/[A-Za-z]:/", re.IGNORECASE)
_POSIX_HOME_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:" + "Users" + "|" + "home" + r")/[A-Za-z0-9._-]+/")
_UNC_PATH_RE = re.compile(
    r"(?<![\\A-Za-z0-9_])\\\\[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9._\u4e00-\u9fff-]*\\[^\s\"'`<>|\\]+"
)
_TILDE_HOME_RE = re.compile(r"(?<![A-Za-z0-9_./\\])~[/\\][A-Za-z0-9._\u4e00-\u9fff-]+")

_REAL_ENDPOINTS = (
    "api." + "openai.com",
    "api." + "anthropic.com",
    "api." + "deepseek.com",
    "generativelanguage." + "googleapis.com",
    "openrouter." + "ai/api",
    "dashscope." + "aliyuncs.com",
)
# 官方四家的地址只许写在连接表里，旧的 DeepSeek 连接自己留着一份；别的文件里出现仍算违规
_ALLOWED_ENDPOINTS = {("src/xinyiju/deepseek.py", "api." + "deepseek.com"),
                      *(("src/xinyiju/connections.py", host) for host in _REAL_ENDPOINTS[:4])}
# 假钥匙、假编号在那一串里写上它就放行；不带的一律当真的
FAKE_MARK = "NOTREAL"
_KEY_PATTERNS = (
    re.compile("sk" + r"-[A-Za-z0-9_-]{20,}"),
    re.compile("AI" + r"za[0-9A-Za-z_-]{30,}"),
    re.compile("gsk" + r"_[A-Za-z0-9]{20,}"),
    re.compile("xai" + r"-[A-Za-z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])" + "AQ" + r"\.[A-Za-z0-9_-]{30,}"),  # Gemini 的新式钥匙
)
# 服务端编号：前缀后面一长串不带分隔的字母数字，里头有数字。files/、batches/ 后面带扩展名的是平常的路径，不算；别的带了也算，回执常照编号存成文件
_ID_PATTERNS = tuple(
    re.compile(r"(?<![A-Za-z0-9_-])" + prefix + r"(?=[A-Za-z]*[0-9])[A-Za-z0-9]{" + str(least) + r",}(?![A-Za-z0-9_-]"
               + (r"|\.[A-Za-z0-9])" if prefix.endswith("/") else ")"))
    for prefix, least in (("msgbatch_", 16), ("batch_", 16), ("file-", 16), ("batches/", 10), ("files/", 10))
)


def find_secrets(text: str) -> list[tuple[str, str]]:
    """像真钥匙、真编号的各串：（叫法，那一串）。带假标记的不算。"""
    return [(kind, m.group()) for kind, patterns in (("钥匙", _KEY_PATTERNS), ("服务端编号", _ID_PATTERNS))
            for pattern in patterns for m in pattern.finditer(text) if FAKE_MARK not in m.group()]


def _masked(text: str) -> str:
    """输出里不照录找到的那一串。"""
    for _, found in find_secrets(text):
        text = text.replace(found, "（略）")
    return text

# 同时覆盖普通链接 [text](target) 与图片链接 ![alt](target)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_VALID_STATUS_WORDS = ("现行", "已结案", "取代", "废止", "草稿")


def _is_env_file(path: Path) -> bool:
    return path.name == ".env" or path.name.startswith(".env.")


def _iter_repo_entries(root: Path) -> list[Path]:
    entries: list[Path] = []
    for path in sorted(root.rglob("*")):
        rel_parts = path.relative_to(root).parts
        if any(part in _SKIP_DIRS for part in rel_parts):
            continue
        if path.is_symlink() or path.is_file():
            entries.append(path)
    return entries


def _is_text_file(path: Path) -> bool:
    if _is_env_file(path) or path.suffix.lower() in _TEXT_EXTS or path.name in _TEXT_EXTS:
        return True
    if path.suffix == "":
        # 没有扩展名的文件：抽样前 8KB 不含 NUL 字节即按文本文件纳入检查
        try:
            with path.open("rb") as fh:
                sample = fh.read(8192)
        except OSError:
            return False
        return b"\x00" not in sample
    return False


def _strip_code_blocks_for_link_scan(text: str) -> list[tuple[int, str]]:
    """返回非 fenced code block 且剥离行内反引号代码后的 (1-based line_no, line_text)。"""
    result: list[tuple[int, str]] = []
    in_fence = False
    for idx, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            cleaned = _INLINE_CODE_RE.sub("", line)
            result.append((idx, cleaned))
    return result


def _extract_link_target(raw_inside_parens: str) -> str:
    """解析 Markdown 链接目标，剥离可选尖括号、可选标题（\"title\" / 'title'）及锚点查询参数。"""
    s = raw_inside_parens.strip()
    if not s:
        return ""
    if s.startswith("<"):
        end = s.find(">")
        if end != -1:
            s = s[1:end].strip()
    else:
        # 带标题写法：[text](path.md "title") -> 只取第一段目标路径
        parts = s.split()
        if parts:
            s = parts[0]
    return s.split("#", 1)[0].split("?", 1)[0].strip()


def check_rule4_status_line(root: Path, md_path: Path) -> RepoViolation | None:
    """规则四：每份 Markdown 文件在标题下第一句写状态。"""
    rel = md_path.relative_to(root).as_posix()
    text = md_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()

    heading_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.lstrip("\ufeff").startswith("# "):
            heading_idx = idx
            break
    if heading_idx is None:
        return RepoViolation(
            rule="rule4_missing_status",
            rel_path=rel,
            line_no=1,
            message="缺少一级标题（# 标题）及标题下第一句状态说明",
        )

    for idx in range(heading_idx + 1, len(lines)):
        candidate = lines[idx].strip()
        if not candidate:
            continue
        cleaned = candidate.lstrip(">").strip()
        if not cleaned:
            continue
        if cleaned.startswith("状态：") and any(w in cleaned for w in _VALID_STATUS_WORDS):
            return None
        return RepoViolation(
            rule="rule4_missing_status",
            rel_path=rel,
            line_no=idx + 1,
            message=f"标题下第一句未写明合法状态（需以‘状态：’开头并标明现行/已结案/被取代等），实际为：{cleaned[:60]!r}",
        )

    return RepoViolation(
        rule="rule4_missing_status",
        rel_path=rel,
        line_no=heading_idx + 1,
        message="标题之后为空，缺少第一句状态说明",
    )


def check_repository(root_dir: Path | str) -> list[RepoViolation]:
    """只扫描指定目录内部，返回违反规则三、规则四的全部地方。"""
    root = Path(root_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"检查目录不存在：{root}")

    violations: list[RepoViolation] = []
    for file_path in _iter_repo_entries(root):
        rel = file_path.relative_to(root).as_posix()

        # 防止符号链接逃逸到仓库外部
        if file_path.is_symlink():
            try:
                resolved_sym = file_path.resolve(strict=False)
                resolved_sym.relative_to(root)
            except ValueError:
                violations.append(
                    RepoViolation(
                        rule="rule3_broken_link",
                        rel_path=rel,
                        line_no=None,
                        message="符号链接指向仓库外部",
                    )
                )
                continue
            if not file_path.exists():
                violations.append(
                    RepoViolation(
                        rule="rule3_broken_link",
                        rel_path=rel,
                        line_no=None,
                        message="符号链接目标不存在",
                    )
                )
                continue
            if file_path.is_dir():
                continue

        violations += [RepoViolation("rule3_real_endpoint_or_key", rel, None, f"文件名里像是带着真的{kind}")
                       for kind, _ in find_secrets(rel)]

        # 规则三：禁止私人书文件（仅放行 tests/fixtures/ 下校验值匹配的已登记公版测试 PDF）
        if file_path.suffix.lower() in _PRIVATE_BOOK_EXTS:
            is_allowed_public_fixture = False
            if (
                file_path.suffix.lower() == ".pdf"
                and rel.startswith("tests/fixtures/")
            ):
                try:
                    file_sha = hashlib.sha256(file_path.read_bytes()).hexdigest()
                    is_allowed_public_fixture = file_sha in _ALLOWED_PUBLIC_FIXTURE_PDF_SHA256
                except OSError:
                    is_allowed_public_fixture = False
            if not is_allowed_public_fixture:
                violations.append(
                    RepoViolation(
                        rule="rule3_private_book",
                        rel_path=rel,
                        line_no=None,
                        message=f"仓库内不允许存放私人书/电子书文件：{file_path.name}",
                    )
                )
            continue

        # 规则三：禁止把 .env 本地环境/密钥文件放进仓库
        if _is_env_file(file_path):
            violations.append(
                RepoViolation(
                    rule="rule3_real_endpoint_or_key",
                    rel_path=rel,
                    line_no=None,
                    message=f"仓库内不允许存放本地环境变量/密钥文件：{file_path.name}",
                )
            )

        if not _is_text_file(file_path):
            continue

        text = file_path.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            # 规则三：禁止本机绝对路径（含 Windows 盘符、file://、POSIX 家目录、UNC 路径与 ~/ 路径）
            if (
                _WIN_ABS_PATH_RE.search(line)
                or _FILE_URL_ABS_RE.search(line)
                or _POSIX_HOME_RE.search(line)
                or _UNC_PATH_RE.search(line)
                or _TILDE_HOME_RE.search(line)
            ):
                violations.append(
                    RepoViolation(
                        rule="rule3_local_path",
                        rel_path=rel,
                        line_no=line_no,
                        message=f"检测到疑似本机绝对路径：{line.strip()[:80]}",
                    )
                )

            # 规则三：禁止真接口地址与真钥匙
            lowered = line.lower()
            for endpoint in _REAL_ENDPOINTS:
                if endpoint in lowered and (rel, endpoint) not in _ALLOWED_ENDPOINTS:
                    violations.append(
                        RepoViolation(
                            rule="rule3_real_endpoint_or_key",
                            rel_path=rel,
                            line_no=line_no,
                            message=f"检测到真接口地址：{endpoint}",
                        )
                    )
            for kind, _ in find_secrets(line):
                violations.append(
                    RepoViolation(
                        rule="rule3_real_endpoint_or_key",
                        rel_path=rel,
                        line_no=line_no,
                        message=f"检测到疑似真实的{kind}（样本里要放的，写上假标记 {FAKE_MARK}）",
                    )
                )

        # Markdown 专项检查：规则三的相对链接（含图片）不断，规则四的标题下第一句写状态
        if file_path.suffix.lower() == ".md":
            for line_no, line in _strip_code_blocks_for_link_scan(text):
                for match in _MD_LINK_RE.finditer(line):
                    raw_inside = match.group(1).strip()
                    if not raw_inside or raw_inside.startswith("#"):
                        continue
                    if raw_inside.startswith(("http://", "https://", "mailto:", "data:")):
                        continue
                    target_no_anchor = _extract_link_target(raw_inside)
                    if not target_no_anchor:
                        continue
                    resolved = (file_path.parent / target_no_anchor).resolve()
                    try:
                        resolved.relative_to(root)
                    except ValueError:
                        violations.append(
                            RepoViolation(
                                rule="rule3_broken_link",
                                rel_path=rel,
                                line_no=line_no,
                                message=f"链接指向仓库外部：{raw_inside}",
                            )
                        )
                        continue
                    if not resolved.exists():
                        violations.append(
                            RepoViolation(
                                rule="rule3_broken_link",
                                rel_path=rel,
                                line_no=line_no,
                                message=f"相对链接目标不存在：{raw_inside}",
                            )
                        )

            rule4_v = check_rule4_status_line(root, file_path)
            if rule4_v is not None:
                violations.append(rule4_v)

    return [RepoViolation(v.rule, _masked(v.rel_path), v.line_no, _masked(v.message)) for v in violations]
