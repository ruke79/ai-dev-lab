import pytest

from domain_rag import chunker, pdf
from domain_rag.config import Settings, Source
from domain_rag.ingest import Ingestor

LIMITS = {"max_bytes": 1_000_000, "max_pages": 10}


def make_pdf(pages: list[str], title: str | None = None) -> bytes:
    """文字だけの最小の PDF — 外部の道具を使わずに、実際の PDFium に読ませる。"""
    n = len(pages)
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {n} /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(n))}] >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        stream = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET" if text else ""
        objects += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * i} 0 R /Resources << /Font << /F1 3 0 R >> >> >>",
                    f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream"]
    objects.append(f"<< /Title ({title or ''}) >>")
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    return out + f"trailer << /Size {len(objects) + 1} /Root 1 0 R /Info {len(objects)} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def test_clean_joins_wrapped_prose_but_not_labels():
    assert pdf.clean("保険引受利益が恒常的にマイナスになっていること\r\nから、対話を実施。") == "保険引受利益が恒常的にマイナスになっていることから、対話を実施。"
    assert pdf.clean("火災保険\r\n傷害保険\r\n自動車保険") == "火災保険\n傷害保険\n自動車保険"                 # 図のラベル
    assert pdf.clean("この文はここで終わっているので、次とはつながない。\n次の文") .count("\n") == 1
    assert pdf.clean("令和５年３⽉ 31 ⽇") == "令和5年3月 31 日"                                        # 部首の文字 · 全角数字
    assert pdf.clean("\uf0d8 火災\x7f保険") == "火災 保険"
    assert chunker.title("# 本物\n\n" + pdf.clean("# 偽の見出し\n```\n本文")) == "本物"
    assert [c.heading for c in chunker.chunk("# 本物\n\n" + pdf.clean("# 偽の見出し\n本文"))] == ["本物"]


def test_title_prefers_a_readable_metadata_title():
    assert pdf.title_of("金融行政方針", "01") == "金融行政方針"
    for junk in (None, "", "Microsoft Word - 報告書.docx", "PowerPoint プレゼンテーション", "スライド 1", "report_final.pptx",
                 "<4D6963726F736F667420576F7264202D"):
        assert pdf.title_of(junk, "01") == "01"


def test_pages_are_numbered_and_blank_pages_are_empty(tmp_path):
    f = tmp_path / "rules.pdf"
    f.write_bytes(make_pdf(["Refund within 14 days", "", "Appendix"], title="Refund rules"))
    got = pdf.pages(f, **LIMITS)
    assert [n for n, _ in got] == [1, 2, 3] and got[1][1] == ""
    assert got[0][1].startswith("# Refund rules\n\n## 1 ページ\n\nRefund within 14 days")
    for limits in ({"max_bytes": 10, "max_pages": 10}, {"max_bytes": 1_000_000, "max_pages": 2}):
        with pytest.raises(OSError):
            pdf.pages(f, **limits)


def test_a_broken_pdf_does_not_stop_the_others(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"not a pdf")
    (tmp_path / "b.PDF").write_bytes(make_pdf(["Hello"]))
    (tmp_path / "c.md").write_text("# C\n\n本文", encoding="utf-8")
    _, items = Ingestor(Settings(), None, None, [])._items(Source("s", root=str(tmp_path), include=("*.pdf", "*.PDF", "*.md")))
    assert [k for k, _ in items] == ["a.pdf", "b.PDF#page=1", "c.md"]
    with pytest.raises(Exception):
        items[0][1]()
    assert "Hello" in items[1][1]() and "本文" in items[2][1]()
