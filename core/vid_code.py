"""从文件名里提取作品番号（JAV code），供 JavBoss / MDCx 两个数据源共用。

为什么不用 guessit：它把 `DASS-823` 读成「剧集 S08E23」，对番号是完全错误的语义。
番号有固定形态，直接按形态抓比通用解析器准得多：

    有码     DASS-823 / SSIS-001 / IPX-123 / ABP-123 / 1PONDO-010101_001
    无码     012318-589 / 123456-789（日期-序号）
    FC2      FC2-PPV-1234567 / FC2PPV-1234567
    素人     SIRO-4567 / 259LUXU-1234
    加勒比   032321-001-carib

清洗顺序很重要：先剥下载站广告前缀（`www.98T.la@`），否则前缀里的点号会干扰边界。
"""

import re

# 下载站/字幕组前缀，例如 www.98T.la@、hhd800.com@
SITE_PREFIX = re.compile(
    r"^\s*(?:www\.)?[A-Za-z0-9][A-Za-z0-9.-]*\.(?:la|com|tv|app|cc|net|xyz|top|site|me|io|vip|club|org|cn)@",
    re.I)

# 常见画质/资源后缀，命中即截断，避免 `DASS-823-4K` 把 4K 当序号
TAIL_NOISE = re.compile(
    r"(?:[-_\s](?:4K|8K|1080P|2160P|720P|HD|FHD|UHD|HEVC|X264|X265|H264|H265|中字|字幕|无码|有码|破解|流出))+$",
    re.I)
# 字母-字母 之间的连字符：ju-fd-835 应读作 jufd-835（一个番号），
# 若保留连字符，std 正则会从 FD-835 起匹配，把 JU 前缀丢掉。
# 只合并两侧都是字母的连字符，数字边界（DASS-823）不动。
LETTER_HYPHEN = re.compile(r"(?<=[A-Za-z])-(?=[A-Za-z])")
# 连续重复分隔符：HEY-ZO--2087 里数字前有两个连字符，std 正则只吃一个，
# 会把整段判为无番号。折叠成单个，兼容手工重命名时的误输入。
DUP_SEP = re.compile(r"[-_]{2,}")

PATTERNS = [
    # FC2-PPV-1234567 / FC2PPV-1234567
    ("fc2", re.compile(r"FC2[-_\s]?PPV[-_\s]?(\d{5,8})", re.I)),
    # 日期-序号式无码：012318-589 / 010123_001
    ("date", re.compile(r"(?<!\d)(\d{6})[-_](\d{3})(?!\d)")),
    # 标准番号：字母前缀 2~7 位 + 可选分隔 + 2~5 位数字
    ("std", re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,7})[-_\s]?(\d{2,5})(?![0-9pPiI])")),
    # 纯数字前缀型（259LUXU-1234 这种反过来写的不处理，避免误判）
    ("num", re.compile(r"(?<!\d)(\d{3}[A-Za-z]{2,5})[-_\s]?(\d{2,4})(?![0-9pPiI])")),
]

# 长得像番号其实是画质/容器/分段标记的前缀，必须排除，否则 HD-1080p 会被认成 HD-1080
BAD_PREFIX = {
    "HD", "FHD", "UHD", "SD", "HQ", "WEB", "DL", "WEBRIP", "WEB", "HDR", "HDR10",
    "X264", "X265", "H264", "H265", "HEVC", "AVC", "AAC", "AC3", "DTS", "ATMOS",
    "MP4", "MKV", "AVI", "RMVB", "WMV", "MOV", "TS", "WEBM", "ISO",
    "PART", "CD", "DISC", "VOL", "EP", "CH", "P", "V", "A", "B",
}
# 分辨率数字（480/540/720/1080 等）不再全局拉黑——JUQ-540、ALDN-540 都是合法番号。
# 改由 PATTERNS 的 (?![0-9pPiI]) 负向前瞻排除「xxx-1080p」这类分辨率写法。


def _ok(prefix: str, digits: str) -> bool:
    if prefix.upper() in BAD_PREFIX:
        return False
    # 纯 4 位且以 0 结尾多半是帧率/码率之类（60fps/30fps）
    if len(digits) == 4 and digits.endswith("00"):
        return False
    return True


def clean(name: str) -> str:
    """只清理用于识别的字符串，不动磁盘文件名。"""
    s = SITE_PREFIX.sub("", name or "")
    s = TAIL_NOISE.sub("", s)
    s = DUP_SEP.sub("-", s)
    s = LETTER_HYPHEN.sub("", s)
    return s.strip()


def extract(name: str) -> str:
    """返回规范番号（大写、字母与数字之间补连字符），识别不出返回空串。"""
    stem = clean(name)
    for kind, pat in PATTERNS:
        if kind in ("std", "num"):
            # 一个文件名里可能先命中画质词（HD-1080p），要继续往后找真正的番号
            for m in pat.finditer(stem):
                if _ok(m.group(1), m.group(2)):
                    return f"{m.group(1).upper()}-{m.group(2)}"
            continue
        m = pat.search(stem)
        if not m:
            continue
        if kind == "fc2":
            return f"FC2-PPV-{m.group(1)}"
        if kind == "date":
            return f"{m.group(1)}-{m.group(2)}"
    return ""


def key(code: str) -> str:
    """去分隔符的归一化键，用于跨源匹配（JavBoss 库里可能写成 DASS823）。"""
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())
