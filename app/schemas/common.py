"""Records shared by several parts of the API."""

from pydantic import BaseModel, Field


class Detail(BaseModel):
    detail: str = Field(description="Human-readable error message.")
    code: str | None = Field(None, description="Machine-readable reason for some errors, such as `portal_timeout`.")


class OkResponse(BaseModel):
    ok: bool = Field(True, description="Always `true`.")


class Section(BaseModel):
    title: str | None = Field(description="Heading of the block, e.g. the semester name.")
    rows: list[dict[str, str]] = Field(description="Table rows: column title -> value.")


class ScrapeResult(BaseModel):
    name: str = Field(description="Target name.")
    url: str = Field(description="Page that was scraped.")
    tables: dict[str, list[dict[str, str]]] = Field(
        description="Tables parsed into records, keyed by table name. Column names are translated to English where known."
    )
    pairs: dict[str, dict[str, str]] = Field(description="Two-column label/value tables, keyed by table name.")
    totals: dict[str, dict[str, str] | None] = Field(
        description="Total row split out of a table (`null` if the table has none)."
    )
    sections: dict[str, list[Section]] = Field(description="Repeating titled tables, e.g. one per semester.")
    fields: dict[str, str | None] = Field(description="Single text values picked out of the page.")


# --- /me/* pages -----------------------------------------------------------------------------
# These keep the scrape envelope (name, url, tables, pairs, totals, sections, fields) but type what
# is inside it. Unused parts of the envelope are always empty. Cells the site leaves blank are `""`.


class PageEnvelope(BaseModel):
    name: str = Field(description="Target name.")
    url: str = Field(description="Page that was scraped.")


class Attachment(BaseModel):
    name: str = Field(description="File name.")
    url: str = Field(description="Link on the university site. It needs the site session, so use `download` instead.")
    file_no: str = Field("", description="File number within the notice or material (`wr_fno`).")
    download: str = Field("", description="API path that downloads the file, e.g. `/api/v1/me/notices/34/files/1`. Send the same `Authorization` header.")


class Assessment(BaseModel):
    id: str = Field(description="Task id: the `id` of the row in the course's `tasks` list.")
    name: str = Field(description="The teacher's own title (`Movzu`), e.g. `Quiz 1`, `Kollokvium` or `Qiymətləndirmə 3`.")
    score: str | None = Field(description="Points earned; `null` until graded.")
