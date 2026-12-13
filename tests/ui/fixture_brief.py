"""A sample brief for layout tests: 12 stories by default (fewer for a quiet day), long titles,
images and fallback tiles."""
import os

from PIL import Image

LONG = "Iceberg REST catalog labels let agents read table and column context across platforms and engines"


def make_brief(tmp, count=12):
    stories = []
    for i in range(count):
        img = None
        if i % 3 != 2:  # every third story uses the fallback tile
            img = os.path.join(tmp, f"t{i}.jpg")
            Image.new("RGB", (640, 336), (20 + 15 * i, 110, 100)).save(img, "JPEG")
        stories.append({
            "tag": "TIPS & BEST PRACTICES" if i == 5 else "AI AGENTS",
            "title": LONG if i % 2 else f"Story {i}: agents review, fix and approve pull requests by policy",
            "summary": "Anthropic's announcement introduces a feature with several details. " * 3,
            "why": "It matters because approval becomes a versioned policy file.",
            "tier": "Official", "source_name": "developers.googleblog.com", "date": "Nov 28, 2026",
            "url": f"https://example.com/{i}", "image_file": img, "image_url": None, "fallback_label": "Catalog labels"})
    return {
        "date": "2026-11-28", "display_date": "Saturday, Nov 28, 2026",
        "headline": "Agents that approve PRs, text-to-SQL that knows when to abstain, and 14M-token training",
        "subtitle": "Claude Ship, MaxText, Mistral in Firefox, GreenLight, Iceberg catalog labels and more.",
        "stories": stories,
        "hiring": {"note": "Monday full review", "items": ['Postings rose 2.3% — <a href="https://hiringlab.org/x" style="color:#0f766e">Indeed Hiring Lab</a>, Nov 24, 2026'], "takeaway": "Target applications."},
        "charts": [{"title": "BIRD Mini-Dev execution accuracy (%, higher is better)", "axis_max": 100,
                    "bars": [{"label": "RubikSQL-HB full pipeline", "value": 75.2, "display": "75.2%"},
                             {"label": "Execution-majority voting", "value": 70.4, "display": "70.4%"}],
                    "source_html": 'Source: <a href="https://arxiv.org/abs/1" style="color:#0f766e">arXiv</a>, Nov 24, 2026.'}],
        "tip": {"text": "Tell the model each measure's grain before it writes SUM over a join.", "url": "https://example.com/tip"},
        "sources": [{"label": "Example — story", "url": "https://example.com/0"}],
    }
