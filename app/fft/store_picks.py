"""A mockup's picks as claude.ai's page store keeps them, read as askdnd's list (Roadmap item 50).

On claude.ai the picks block saves `answers/verdict` as one value per question: `{"cq1": "handoffs", …, "notes", "at"}`.
askdnd keeps picks as `[{name, value, label}]`, the label the question's code and the option's words ("CQ1 A · Handoffs"),
as the page itself hands them over inside askdnd. The labels come from the page's own picks form, read the way its
script reads them (the fieldset's legend before "·", then the option's first words), so an answer brought in from
claude.ai reads the same as one saved in askdnd."""

from html.parser import HTMLParser

NOT_PICKS = {"notes", "at"}  # (the store's other fields)


class _Options(HTMLParser):
    """Every radio option of a page's picks form: (name, value) → its label."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.labels: dict[tuple[str, str], str] = {}
        self.order: list[str] = []  # (the questions' names, in the page's order)
        self._legend = ""
        self._in_legend = False
        self._opt: tuple[str, str] | None = None  # (the option being read: its input seen, its words not yet)
        self._span_depth = 0
        self._words = ""
        self._stop = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "fieldset":
            self._legend = ""
        elif tag == "legend":
            self._in_legend, self._legend = True, ""
        elif tag == "label":
            self._opt, self._span_depth, self._words, self._stop = None, 0, "", False
        elif tag == "input" and (a.get("type") or "").lower() == "radio" and a.get("name"):
            self._opt = (a["name"], a.get("value") or "")
            if a["name"] not in self.order:
                self.order.append(a["name"])
        elif tag == "span" and self._opt is not None:
            self._span_depth += 1
        elif self._opt is not None and self._span_depth >= 1 and self._words:
            self._stop = True  # (the option's words end at its span's first inner tag, as the page's script takes firstChild)

    def handle_endtag(self, tag):
        if tag == "legend":
            self._in_legend = False
        elif tag == "span" and self._opt is not None and self._span_depth:
            self._span_depth -= 1
            if self._span_depth == 0:
                self._done()
        elif tag == "label" and self._opt is not None:
            self._done()

    def handle_data(self, data):
        if self._in_legend:
            self._legend += data
        elif self._opt is not None and self._span_depth == 1 and not self._stop:  # (the option's own words, not its "my pick" mark)
            self._words += data

    def _done(self):
        if self._opt is not None and self._opt not in self.labels:
            code = self._legend.split("·")[0].strip()
            words = " ".join(self._words.split())
            self.labels[self._opt] = f"{code} {words}".strip() if words else ""
        self._opt = None


def options(html: str) -> _Options:
    p = _Options()
    try:
        p.feed(html or "")
        p.close()
    except Exception:  # (a page that doesn't parse gives no labels: the values still come in)
        pass
    return p


def from_store(data: dict, html: str | None) -> dict:
    """claude.ai's `answers/verdict` document → askdnd's picks: `{"picks": [{name, value, label}], "notes", "at"}`.
    Already in askdnd's shape, it's returned as it is. Questions come in the page's order, then any the page no longer
    has; a value the page doesn't offer keeps its bare value as its label (it still reads, as the value)."""
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("picks"), list):
        return data
    page = options(html or "")
    keys = [n for n in data if n not in NOT_PICKS and isinstance(n, str) and isinstance(data[n], str)]
    if page.order:  # (the page's own questions only: a stray field in the store is never a pick; the review of #599)
        keys = [n for n in keys if n in page.order]
    names = sorted(keys, key=lambda n: page.order.index(n) if n in page.order else len(page.order))
    picks = [{"name": n, "value": str(data[n] or ""), "label": page.labels.get((n, str(data[n] or "")), "")} for n in names]
    return {"picks": picks, "notes": str(data.get("notes") or ""), "at": data.get("at")}
