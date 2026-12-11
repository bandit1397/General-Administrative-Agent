"""법령 원문 갱신.

국가법령정보센터(law.go.kr)의 법령을 Markdown 으로 옮겨 두는 공개 저장소 legalize-kr 에서
knowledge/laws/ 아래 법령을 내려받고, 시행일·공포번호가 바뀐 것을 알려 줍니다.

- 법령 원문은 저작권법 제7조에 따라 보호받지 않는 저작물입니다.
- 미러이므로, 갱신 후 국가법령정보센터 화면의 시행일·법률번호와 일치하는지 한 번 확인하세요.

실행:  .venv/Scripts/python scripts/update_laws.py [--check]
"""
from __future__ import annotations

import argparse
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LAWS_DIR = ROOT / "knowledge" / "laws"
BASE = "https://raw.githubusercontent.com/legalize-kr/legalize-kr/main/kr"
OFFICIAL_PREFIX = "https://www.law.go.kr/"

# 관리할 법령: 법령명 -> 받을 문서 종류
LAWS = {
    "출입국관리법": ["법률", "시행령", "시행규칙"],
    "국적법": ["법률", "시행령", "시행규칙"],
}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def front_matter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    return yaml.safe_load(text[3:end]) or {} if end > 0 else {}


def fetch(law: str, kind: str) -> str:
    url = f"{BASE}/{urllib.parse.quote(law)}/{urllib.parse.quote(kind)}.md"
    req = urllib.request.Request(url, headers={"User-Agent": "general-administrative-agent/update_laws"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8")


def validate(text: str, law: str, kind: str) -> dict:
    meta = front_matter(text)
    title = law if kind == "법률" else f"{law} {kind}"
    if meta.get("제목") != title:
        raise ValueError(f"제목이 다릅니다: {meta.get('제목')!r} (기대값 {title!r})")
    if not str(meta.get("출처", "")).startswith(OFFICIAL_PREFIX):
        raise ValueError("출처가 국가법령정보센터가 아닙니다.")
    if "##### 제1조" not in text:
        raise ValueError("조문이 없습니다.")
    return meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="파일을 바꾸지 않고 변경 여부만 확인")
    args = ap.parse_args()
    changed = 0
    for law, kinds in LAWS.items():
        for kind in kinds:
            path = LAWS_DIR / law / f"{kind}.md"
            old = front_matter(path.read_text(encoding="utf-8")) if path.exists() else {}
            try:
                text = fetch(law, kind)
                meta = validate(text, law, kind)
            except Exception as e:  # 한 법령이 실패해도 나머지는 계속합니다.
                print(f"✖ {law} {kind}: {e}")
                continue
            new_key = (meta.get("시행일자"), str(meta.get("공포번호")))
            old_key = (old.get("시행일자"), str(old.get("공포번호"))) if old else None
            label = f"{meta['제목']} (시행 {meta.get('시행일자')}, 공포번호 {meta.get('공포번호')})"
            if new_key == old_key:
                print(f"  변경 없음  {label}")
                continue
            changed += 1
            print(f"● {'신규' if old_key is None else '개정'}  {label}"
                  + (f"  ← 이전 시행 {old_key[0]}" if old_key else ""))
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
    print(f"\n{changed}건 {'변경 예정' if args.check else '갱신'}."
          + (" 규칙 카드의 기준과 수수료도 함께 검토하세요." if changed else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
