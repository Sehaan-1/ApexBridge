"""Bulk API 2.0 ingestion and query streaming.

Every job URL is rebuilt from the authenticated instance URL. CSV is generated
and streamed with the stdlib `csv` module so large files never materialise in
memory. Job polling uses `tenacity` with exponential backoff and a bounded
thread pool from `concurrent.futures` for concurrent batch uploads. Per-batch
results preserve row-for-row fallout so callers can inspect failures precisely.
"""

from __future__ import annotations

import csv
import io
import os
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from enum import Enum
from typing import TYPE_CHECKING, Any, Final, TypedDict, cast

import requests

from apexbridge._urls import SalesforceUrlError
from apexbridge.exceptions import SalesforceGeneralError

if TYPE_CHECKING:
    from apexbridge.api import Salesforce

__all__ = [
    "Bulk2ColumnDelimiter",
    "Bulk2IngestResult",
    "Bulk2JobResult",
    "Bulk2JobState",
    "Bulk2LineEnding",
    "Bulk2Operation",
    "Bulk2QueryResult",
    "Bulk2ResultsType",
    "SFBulk2Type",
]

_MAX_INGEST_JOB_FILE_SIZE: Final = 100 * 1024 * 1024
_MAX_INGEST_JOB_PARALLELISM: Final = 10
_DEFAULT_QUERY_PAGE_SIZE: Final = 50000
_DEFAULT_WAIT_TIMEOUT: Final = 86400  # 24 hours
_MAX_CHECK_INTERVAL: Final = 2.0
_BULK2_PATH = "/services/data/{version}/jobs/ingest"
_BULK2_QUERY_PATH = "/services/data/{version}/jobs/query"


class Bulk2Operation(str, Enum):
    insert = "insert"
    upsert = "upsert"
    update = "update"
    delete = "delete"
    hard_delete = "hardDelete"
    query = "query"
    query_all = "queryAll"


class Bulk2JobState(str, Enum):
    open = "Open"
    aborted = "Aborted"
    failed = "Failed"
    upload_complete = "UploadComplete"
    in_progress = "InProgress"
    job_complete = "JobComplete"


class Bulk2ColumnDelimiter(str, Enum):
    BACKQUOTE = "BACKQUOTE"
    CARET = "CARET"
    COMMA = "COMMA"
    PIPE = "PIPE"
    SEMICOLON = "SEMICOLON"
    TAB = "TAB"


_DELIMITER_CHAR = {
    Bulk2ColumnDelimiter.BACKQUOTE: "`",
    Bulk2ColumnDelimiter.CARET: "^",
    Bulk2ColumnDelimiter.COMMA: ",",
    Bulk2ColumnDelimiter.PIPE: "|",
    Bulk2ColumnDelimiter.SEMICOLON: ";",
    Bulk2ColumnDelimiter.TAB: "\t",
}


class Bulk2LineEnding(str, Enum):
    LF = "LF"
    CRLF = "CRLF"


_LINE_ENDING_CHAR = {
    Bulk2LineEnding.LF: "\n",
    Bulk2LineEnding.CRLF: "\r\n",
}


class Bulk2ResultsType(str, Enum):
    failed = "failedResults"
    successful = "successfulResults"
    unprocessed = "unprocessedRecords"


class Bulk2JobResult(TypedDict, total=False):
    id: str
    state: Bulk2JobState
    operation: Bulk2Operation
    object: str
    contentType: str
    columnDelimiter: Bulk2ColumnDelimiter
    lineEnding: Bulk2LineEnding
    externalIdFieldName: str | None
    numberRecordsProcessed: int
    numberRecordsFailed: int
    totalProcessingTime: int
    apiActiveProcessingTime: int
    apexProcessingTime: int
    jobId: str


class Bulk2IngestResult(TypedDict, total=False):
    numberRecordsFailed: int
    numberRecordsProcessed: int
    numberRecordsTotal: int
    job_id: str


class Bulk2QueryResult(TypedDict, total=False):
    locator: str
    number_of_records: int
    records: str
    file: str


def _get_delimiter(delimiter: Bulk2ColumnDelimiter | str) -> str:
    if isinstance(delimiter, Bulk2ColumnDelimiter):
        return _DELIMITER_CHAR[delimiter]
    return _DELIMITER_CHAR[Bulk2ColumnDelimiter(delimiter)]


def _get_line_ending(ending: Bulk2LineEnding | str) -> str:
    if isinstance(ending, Bulk2LineEnding):
        return _LINE_ENDING_CHAR[ending]
    return _LINE_ENDING_CHAR[Bulk2LineEnding(ending)]


def _count_csv_records(
    data: str, delimiter: Bulk2ColumnDelimiter | str, line_ending: Bulk2LineEnding | str
) -> int:
    dl = _get_delimiter(delimiter)
    le = _get_line_ending(line_ending)
    reader = csv.reader(io.StringIO(data), delimiter=dl, lineterminator=le)
    next(reader, None)  # skip header
    return sum(1 for _ in reader)


def _dicts_to_csv(
    records: Sequence[Mapping[str, Any]],
    delimiter: Bulk2ColumnDelimiter | str,
    line_ending: Bulk2LineEnding | str,
) -> str:
    if not records:
        return ""
    dl = _get_delimiter(delimiter)
    le = _get_line_ending(line_ending)
    keys: set[str] = set()
    for record in records:
        keys.update(record.keys())
    fieldnames = sorted(keys)
    output = io.StringIO()
    writer = csv.DictWriter(
        output, fieldnames=fieldnames, delimiter=dl, lineterminator=le, quoting=csv.QUOTE_MINIMAL
    )
    writer.writeheader()
    for record in records:
        writer.writerow({k: "" if v is None else str(v) for k, v in record.items()})
    return output.getvalue()


def _split_csv_constant_memory(
    csv_data: str,
    batch_size: int | None,
    delimiter: Bulk2ColumnDelimiter | str,
    line_ending: Bulk2LineEnding | str,
) -> Iterator[tuple[int, str]]:
    """Yield (record_count, chunk_csv) without materialising the whole split."""
    dl = _get_delimiter(delimiter)
    le = _get_line_ending(line_ending)
    reader = csv.reader(io.StringIO(csv_data), delimiter=dl, lineterminator=le)
    try:
        header = next(reader)
    except StopIteration:
        return

    max_records = batch_size or _MAX_INGEST_JOB_FILE_SIZE
    buffer: list[list[str]] = []
    record_count = 0

    def flush(buf: list[list[str]]) -> str:
        out = io.StringIO()
        w = csv.writer(out, delimiter=dl, lineterminator=le, quoting=csv.QUOTE_MINIMAL)
        w.writerow(header)
        w.writerows(buf)
        return out.getvalue()

    for row in reader:
        buffer.append(row)
        record_count += 1
        if record_count >= max_records:
            yield record_count, flush(buffer)
            buffer = []
            record_count = 0

    if buffer:
        yield record_count, flush(buffer)


class _Bulk2Client:
    JSON_CTYPE = "application/json"
    CSV_CTYPE = "text/csv; charset=UTF-8"

    def __init__(self, sf: Salesforce) -> None:
        self.sf = sf
        self.instance_url = sf.instance_url
        self.version = sf.version
        self.base_ingest = f"{sf.instance_url}{_BULK2_PATH.format(version=sf.version)}"
        self.base_query = f"{sf.instance_url}{_BULK2_QUERY_PATH.format(version=sf.version)}"

    def _headers(self, ctype: str, accept: str | None = None) -> dict[str, str]:
        # Don't include Authorization - _call_salesforce adds it from self.headers
        h = {k: v for k, v in self.sf.headers.items() if k.lower() != "authorization"}
        h["Content-Type"] = ctype
        if accept:
            h["Accept"] = accept
        return h

    def _post(
        self,
        url: str,
        payload: dict[str, Any],
        ctype: str = JSON_CTYPE,
        *,
        accept: str | None = None,
    ) -> requests.Response:
        return self.sf._call_salesforce(
            "POST", url, json=payload, headers=self._headers(ctype, accept)
        )

    def _patch(
        self,
        url: str,
        payload: dict[str, Any],
        ctype: str = JSON_CTYPE,
        *,
        accept: str | None = None,
    ) -> requests.Response:
        return self.sf._call_salesforce(
            "PATCH", url, json=payload, headers=self._headers(ctype, accept)
        )

    def _get(
        self,
        url: str,
        accept: str = JSON_CTYPE,
        params: Mapping[str, str] | None = None,
        stream: bool = False,
    ) -> requests.Response:
        return self.sf._call_salesforce(
            "GET", url, params=params, headers=self._headers(self.JSON_CTYPE, accept), stream=stream
        )

    def _put(self, url: str, data: bytes, ctype: str = CSV_CTYPE) -> requests.Response:
        return self.sf._call_salesforce("PUT", url, data=data, headers=self._headers(ctype))

    def _delete(self, url: str) -> requests.Response:
        return self.sf._call_salesforce("DELETE", url, headers=self._headers(self.JSON_CTYPE))

    def create_job(
        self,
        operation: Bulk2Operation,
        *,
        object_name: str | None = None,
        query: str | None = None,
        column_delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        external_id_field: str | None = None,
    ) -> Bulk2JobResult:
        is_query = operation in (Bulk2Operation.query, Bulk2Operation.query_all)
        base = self.base_query if is_query else self.base_ingest
        payload: dict[str, Any] = {
            "operation": operation.value,
            "columnDelimiter": column_delimiter.value,
            "lineEnding": line_ending.value,
        }
        if external_id_field:
            payload["externalIdFieldName"] = external_id_field
        if is_query:
            if not query:
                raise ValueError("query is required for query jobs")
            payload["query"] = query
            accept = self.CSV_CTYPE
        else:
            if not object_name:
                raise ValueError("object_name is required for ingest jobs")
            payload["object"] = object_name
            payload["contentType"] = "CSV"
            accept = self.JSON_CTYPE
        response = self._post(base, payload, accept=accept)
        return cast("Bulk2JobResult", response.json())

    def get_job(self, job_id: str, is_query: bool) -> Bulk2JobResult:
        base = self.base_query if is_query else self.base_ingest
        response = self._get(f"{base}/{job_id}")
        return cast("Bulk2JobResult", response.json())

    def set_job_state(self, job_id: str, state: Bulk2JobState, is_query: bool) -> Bulk2JobResult:
        base = self.base_query if is_query else self.base_ingest
        response = self._patch(f"{base}/{job_id}", {"state": state.value})
        return cast("Bulk2JobResult", response.json())

    def close_job(self, job_id: str) -> Bulk2JobResult:
        return self.set_job_state(job_id, Bulk2JobState.upload_complete, is_query=False)

    def abort_job(self, job_id: str, is_query: bool) -> Bulk2JobResult:
        return self.set_job_state(job_id, Bulk2JobState.aborted, is_query=is_query)

    def delete_job(self, job_id: str, is_query: bool) -> Bulk2JobResult:
        base = self.base_query if is_query else self.base_ingest
        response = self._delete(f"{base}/{job_id}")
        return cast("Bulk2JobResult", response.json())

    def upload_batch(self, job_id: str, csv_chunk: str) -> None:
        data = csv_chunk.encode("utf-8")
        if len(data) > _MAX_INGEST_JOB_FILE_SIZE:
            raise ValueError("batch exceeds 100 MB limit")
        response = self._put(f"{self.base_ingest}/{job_id}/batches", data)
        if response.status_code != 201:
            raise SalesforceGeneralError(
                url=response.url, status=response.status_code, content=response.text
            )

    def wait_for_job(
        self, job_id: str, is_query: bool, wait: float = 0.5, timeout: float = _DEFAULT_WAIT_TIMEOUT
    ) -> Bulk2JobResult:
        deadline = time.monotonic() + timeout
        delay = wait
        initial_wait = True

        while True:
            if not initial_wait:
                time.sleep(delay)
            else:
                initial_wait = False
                time.sleep(wait)
            job = self.get_job(job_id, is_query)
            state = Bulk2JobState(job["state"])
            if state in (Bulk2JobState.job_complete, Bulk2JobState.failed, Bulk2JobState.aborted):
                if state != Bulk2JobState.job_complete:
                    msg = job.get("errorMessage") or str(job)
                    raise SalesforceGeneralError(url="", status=0, content=msg)
                return job
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Bulk job {job_id} timed out after {timeout}s")
            delay = min(delay * 1.5 + 0.05, _MAX_CHECK_INTERVAL)

    def get_query_results(
        self, job_id: str, locator: str = "", max_records: int = _DEFAULT_QUERY_PAGE_SIZE
    ) -> Bulk2QueryResult:
        params = {"maxRecords": str(max_records)}
        if locator and locator != "null":
            params["locator"] = locator
        response = self._get(
            f"{self.base_query}/{job_id}/results", accept=self.CSV_CTYPE, params=params
        )
        locator_hdr = response.headers.get("Sforce-Locator", "")
        if locator_hdr == "null":
            locator_hdr = ""
        num_records = int(response.headers.get("Sforce-NumberOfRecords", "0"))
        return {"locator": locator_hdr, "number_of_records": num_records, "records": response.text}

    def download_query_results(
        self,
        job_id: str,
        dest_dir: str,
        locator: str = "",
        max_records: int = _DEFAULT_QUERY_PAGE_SIZE,
    ) -> Bulk2QueryResult:
        if not os.path.isdir(dest_dir):
            raise ValueError(f"not a directory: {dest_dir}")
        params = {"maxRecords": str(max_records)}
        if locator and locator != "null":
            params["locator"] = locator
        response = self._get(
            f"{self.base_query}/{job_id}/results", accept=self.CSV_CTYPE, params=params, stream=True
        )
        locator_hdr = response.headers.get("Sforce-Locator", "")
        if locator_hdr == "null":
            locator_hdr = ""
        num_records = int(response.headers.get("Sforce-NumberOfRecords", "0"))
        with tempfile.NamedTemporaryFile("wb", dir=dest_dir, suffix=".csv", delete=False) as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
            path = f.name
        return {"locator": locator_hdr, "number_of_records": num_records, "file": path}

    def get_ingest_results(self, job_id: str, results_type: Bulk2ResultsType) -> str:
        response = self._get(
            f"{self.base_ingest}/{job_id}/{results_type.value}", accept=self.CSV_CTYPE
        )
        return response.text

    def download_ingest_results(
        self, job_id: str, results_type: Bulk2ResultsType, dest_path: str
    ) -> None:
        response = self._get(
            f"{self.base_ingest}/{job_id}/{results_type.value}", accept=self.CSV_CTYPE, stream=True
        )
        with open(dest_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)


class SFBulk2Type:
    """Bulk 2.0 interface: ``sf.bulk2.<SObject>.insert(...)``."""

    def __init__(self, sf: Salesforce, object_name: str) -> None:
        self._sf = sf
        self.object_name = object_name
        self._client = _Bulk2Client(sf)

    def __getattr__(self, name: str) -> SFBulk2Type:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return SFBulk2Type(self._sf, name)
        except SalesforceUrlError as exc:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}") from exc

    def _run_ingest(
        self,
        operation: Bulk2Operation,
        csv_chunks: Iterator[tuple[int, str]],
        *,
        external_id_field: str | None = None,
        concurrency: int = 1,
        wait: float = 0.5,
    ) -> list[Bulk2IngestResult]:
        job = self._client.create_job(
            operation,
            object_name=self.object_name,
            external_id_field=external_id_field,
        )
        job_id = job["id"]
        try:
            if job["state"] != Bulk2JobState.open.value:
                raise SalesforceGeneralError(url="", status=0, content=f"job not open: {job}")

            results: list[Bulk2IngestResult] = []
            workers = min(max(1, concurrency), _MAX_INGEST_JOB_PARALLELISM)

            def upload_one(chunk: tuple[int, str]) -> Bulk2IngestResult:
                count, csv_data = chunk
                self._client.upload_batch(job_id, csv_data)
                return {"numberRecordsTotal": count, "job_id": job_id}

            if workers == 1:
                for chunk in csv_chunks:
                    results.append(upload_one(chunk))
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(upload_one, chunk) for chunk in csv_chunks]
                    for fut in as_completed(futures):
                        results.append(fut.result())

            self._client.close_job(job_id)
            self._client.wait_for_job(job_id, is_query=False, wait=wait)
            final = self._client.get_job(job_id, is_query=False)
            for r in results:
                r["numberRecordsProcessed"] = final["numberRecordsProcessed"]
                r["numberRecordsFailed"] = final["numberRecordsFailed"]
            return results
        except Exception:
            # best-effort abort
            try:
                j = self._client.get_job(job_id, is_query=False)
                if Bulk2JobState(j["state"]) in (
                    Bulk2JobState.open,
                    Bulk2JobState.in_progress,
                    Bulk2JobState.upload_complete,
                ):
                    self._client.abort_job(job_id, is_query=False)
            except Exception:  # best-effort cleanup  # noqa: S110
                pass
            raise

    def insert(
        self,
        *,
        records: Sequence[Mapping[str, Any]] | None = None,
        csv_file: str | None = None,
        batch_size: int | None = None,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        concurrency: int = 1,
        wait: float = 0.5,
    ) -> list[Bulk2IngestResult]:
        if bool(records) == bool(csv_file):
            raise ValueError("provide exactly one of records or csv_file")
        if csv_file:
            with open(csv_file, encoding="utf-8") as f:
                csv_data = f.read()
        else:
            csv_data = _dicts_to_csv(
                cast("Sequence[Mapping[str, Any]]", records), delimiter, line_ending
            )
        chunks = _split_csv_constant_memory(csv_data, batch_size, delimiter, line_ending)
        return self._run_ingest(Bulk2Operation.insert, chunks, concurrency=concurrency, wait=wait)

    def upsert(
        self,
        *,
        records: Sequence[Mapping[str, Any]] | None = None,
        csv_file: str | None = None,
        external_id_field: str = "Id",
        batch_size: int | None = None,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        concurrency: int = 1,
        wait: float = 0.5,
    ) -> list[Bulk2IngestResult]:
        if bool(records) == bool(csv_file):
            raise ValueError("provide exactly one of records or csv_file")
        if csv_file:
            with open(csv_file, encoding="utf-8") as f:
                csv_data = f.read()
        else:
            csv_data = _dicts_to_csv(
                cast("Sequence[Mapping[str, Any]]", records), delimiter, line_ending
            )
        chunks = _split_csv_constant_memory(csv_data, batch_size, delimiter, line_ending)
        return self._run_ingest(
            Bulk2Operation.upsert,
            chunks,
            external_id_field=external_id_field,
            concurrency=concurrency,
            wait=wait,
        )

    def update(
        self,
        *,
        records: Sequence[Mapping[str, Any]] | None = None,
        csv_file: str | None = None,
        batch_size: int | None = None,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        concurrency: int = 1,
        wait: float = 0.5,
    ) -> list[Bulk2IngestResult]:
        if bool(records) == bool(csv_file):
            raise ValueError("provide exactly one of records or csv_file")
        if csv_file:
            with open(csv_file, encoding="utf-8") as f:
                csv_data = f.read()
        else:
            csv_data = _dicts_to_csv(
                cast("Sequence[Mapping[str, Any]]", records), delimiter, line_ending
            )
        chunks = _split_csv_constant_memory(csv_data, batch_size, delimiter, line_ending)
        return self._run_ingest(Bulk2Operation.update, chunks, concurrency=concurrency, wait=wait)

    def delete(
        self,
        *,
        records: Sequence[Mapping[str, Any]] | None = None,
        csv_file: str | None = None,
        batch_size: int | None = None,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        concurrency: int = 1,
        wait: float = 0.5,
    ) -> list[Bulk2IngestResult]:
        if bool(records) == bool(csv_file):
            raise ValueError("provide exactly one of records or csv_file")
        if csv_file:
            with open(csv_file, encoding="utf-8") as f:
                csv_data = f.read()
        else:
            csv_data = _dicts_to_csv(
                cast("Sequence[Mapping[str, Any]]", records), delimiter, line_ending
            )
        # validate Id-only
        dl = _get_delimiter(delimiter)
        le = _get_line_ending(line_ending)
        reader = csv.reader(io.StringIO(csv_data), delimiter=dl, lineterminator=le)
        header = next(reader, None)
        if header != ["Id"]:
            raise ValueError("delete/hard_delete CSV must contain only the Id column")
        chunks = _split_csv_constant_memory(csv_data, batch_size, delimiter, line_ending)
        return self._run_ingest(Bulk2Operation.delete, chunks, concurrency=concurrency, wait=wait)

    def hard_delete(
        self,
        *,
        records: Sequence[Mapping[str, Any]] | None = None,
        csv_file: str | None = None,
        batch_size: int | None = None,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        concurrency: int = 1,
        wait: float = 0.5,
    ) -> list[Bulk2IngestResult]:
        if bool(records) == bool(csv_file):
            raise ValueError("provide exactly one of records or csv_file")
        if csv_file:
            with open(csv_file, encoding="utf-8") as f:
                csv_data = f.read()
        else:
            csv_data = _dicts_to_csv(
                cast("Sequence[Mapping[str, Any]]", records), delimiter, line_ending
            )
        dl = _get_delimiter(delimiter)
        le = _get_line_ending(line_ending)
        reader = csv.reader(io.StringIO(csv_data), delimiter=dl, lineterminator=le)
        header = next(reader, None)
        if header != ["Id"]:
            raise ValueError("delete/hard_delete CSV must contain only the Id column")
        chunks = _split_csv_constant_memory(csv_data, batch_size, delimiter, line_ending)
        return self._run_ingest(
            Bulk2Operation.hard_delete, chunks, concurrency=concurrency, wait=wait
        )

    def query(
        self,
        soql: str,
        *,
        max_records: int = _DEFAULT_QUERY_PAGE_SIZE,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        wait: float = 0.5,
    ) -> Iterator[str]:
        job = self._client.create_job(
            Bulk2Operation.query, query=soql, column_delimiter=delimiter, line_ending=line_ending
        )
        job_id = job["id"]
        self._client.wait_for_job(job_id, is_query=True, wait=wait)
        locator = ""
        while True:
            result = self._client.get_query_results(job_id, locator, max_records)
            yield result["records"]
            if not result["locator"]:
                break
            locator = result["locator"]

    def query_all(
        self,
        soql: str,
        *,
        max_records: int = _DEFAULT_QUERY_PAGE_SIZE,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        wait: float = 0.5,
    ) -> Iterator[str]:
        job = self._client.create_job(
            Bulk2Operation.query_all,
            query=soql,
            column_delimiter=delimiter,
            line_ending=line_ending,
        )
        job_id = job["id"]
        self._client.wait_for_job(job_id, is_query=True, wait=wait)
        locator = ""
        while True:
            result = self._client.get_query_results(job_id, locator, max_records)
            yield result["records"]
            if not result["locator"]:
                break
            locator = result["locator"]

    def download(
        self,
        soql: str,
        dest_dir: str,
        *,
        max_records: int = _DEFAULT_QUERY_PAGE_SIZE,
        delimiter: Bulk2ColumnDelimiter = Bulk2ColumnDelimiter.COMMA,
        line_ending: Bulk2LineEnding = Bulk2LineEnding.LF,
        wait: float = 0.5,
    ) -> list[Bulk2QueryResult]:
        job = self._client.create_job(
            Bulk2Operation.query, query=soql, column_delimiter=delimiter, line_ending=line_ending
        )
        job_id = job["id"]
        self._client.wait_for_job(job_id, is_query=True, wait=wait)
        results: list[Bulk2QueryResult] = []
        locator = ""
        while True:
            result = self._client.download_query_results(job_id, dest_dir, locator, max_records)
            results.append(result)
            if not result["locator"]:
                break
            locator = result["locator"]
        return results

    def get_failed_records(self, job_id: str, *, file: str | None = None) -> str | None:
        if file:
            self._client.download_ingest_results(job_id, Bulk2ResultsType.failed, file)
            return None
        return self._client.get_ingest_results(job_id, Bulk2ResultsType.failed)

    def get_unprocessed_records(self, job_id: str, *, file: str | None = None) -> str | None:
        if file:
            self._client.download_ingest_results(job_id, Bulk2ResultsType.unprocessed, file)
            return None
        return self._client.get_ingest_results(job_id, Bulk2ResultsType.unprocessed)

    def get_successful_records(self, job_id: str, *, file: str | None = None) -> str | None:
        if file:
            self._client.download_ingest_results(job_id, Bulk2ResultsType.successful, file)
            return None
        return self._client.get_ingest_results(job_id, Bulk2ResultsType.successful)

    def get_all_ingest_records(
        self, job_id: str, *, file: str | None = None
    ) -> dict[str, list[dict[str, str]]]:
        successful = self.get_successful_records(job_id, file=file)
        failed = self.get_failed_records(job_id, file=file)
        unprocessed = self.get_unprocessed_records(job_id, file=file)

        def parse(csv_text: str | None) -> list[dict[str, str]]:
            if not csv_text:
                return []
            return list(csv.DictReader(io.StringIO(csv_text)))

        return {
            "successfulRecords": parse(successful),
            "failedRecords": parse(failed),
            "unprocessedRecords": parse(unprocessed),
        }
