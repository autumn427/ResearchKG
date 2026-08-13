from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, Sequence

import numpy as np


SEMANTIC_SCHEMA_VERSION = "researchkg.semantic_index.v1"
SEMANTIC_QUERY_VERSION = "researchkg.semantic_query.v2"
DEFAULT_MODEL_PATH = Path("/tos-mlp-zgci/.researchkg_models/Erlangshen-Roberta-110M-NLI")

QUERY_CANDIDATE_POOL = 200
QUERY_RRF_K = 60
QUERY_VECTOR_RRF_WEIGHT = 0.75
QUERY_LEXICAL_RRF_WEIGHT = 2.5
QUERY_TERM_RRF_WEIGHT = 4.0


_QUERY_SPLIT = re.compile(r"[\s，。；：、,;:/（）()]+|(?:以及|关于|基于|面向|与|和|及)")
_QUERY_CONCEPT_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "数字经济": ("互联网", "平台经济", "数字化"),
    "制造业转型": ("制造业升级", "制造业结构优化", "制造业生产率"),
    "转型": ("升级", "变革"),
    "数字化": ("信息化", "大数据", "智能化"),
    "乡村": ("农村",),
    "农村": ("乡村",),
    "乡村振兴": ("农村发展",),
    "农村金融": ("金融支农", "数字普惠金融"),
    "共同富裕": ("收入分配", "三次分配"),
    "教育治理": ("教育信息化", "教育大数据", "智慧教育"),
    "马克思主义中国化": ("马克思主义中国化时代化",),
}
_QUERY_CONCEPT_TERMS = (
    "数字经济", "制造业", "制造业转型", "转型", "共同富裕", "收入分配",
    "乡村振兴", "农村金融", "教育治理", "教育", "治理", "数字化",
    "马克思主义中国化", "马克思主义", "中国化",
)
_LOW_INFORMATION_QUERY_TERMS = {"研究", "分析", "影响", "机制", "路径", "问题", "视角"}


def expanded_query_terms(query: str, *, max_terms: int = 24) -> list[str]:
    """Return deterministic Chinese concept terms for lexical recall and reranking."""
    normalized = " ".join(str(query or "").split()).strip()
    if not normalized:
        return []
    terms: list[str] = [normalized]
    terms.extend(part.strip() for part in _QUERY_SPLIT.split(normalized) if len(part.strip()) >= 2)
    for concept in _QUERY_CONCEPT_TERMS:
        if concept in normalized:
            terms.append(concept)
    for concept, expansions in _QUERY_CONCEPT_EXPANSIONS.items():
        if concept in normalized:
            terms.extend(expansions)
    output: list[str] = []
    for term in terms:
        term = term.strip()
        if len(term) < 2 or term in _LOW_INFORMATION_QUERY_TERMS or term in output:
            continue
        output.append(term)
        if len(output) >= max_terms:
            break
    return output


def fuse_query_candidates(
    semantic_rows: Sequence[dict[str, Any]],
    lexical_rows: Sequence[dict[str, Any]],
    term_rows: Sequence[dict[str, Any]],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """Fuse auditable query channels with the production semantic-query policy."""

    candidates: dict[str, dict[str, Any]] = {}
    for rank, row in enumerate(semantic_rows, start=1):
        record = {**row}
        record["vector_rank"] = rank
        record["lexical_rank"] = None
        record["retrieval_sources"] = ["semantic_vector"]
        record["query_score"] = QUERY_VECTOR_RRF_WEIGHT / (QUERY_RRF_K + rank)
        candidates[str(row["node_id"])] = record
    for rank, row in enumerate(lexical_rows, start=1):
        node_id = str(row["node_id"])
        record = candidates.get(node_id)
        if record is None:
            record = {
                **row,
                "vector_rank": None,
                "retrieval_sources": [],
                "query_score": 0.0,
            }
            candidates[node_id] = record
        record["lexical_rank"] = rank
        record["retrieval_sources"].append("lexical_fts")
        record["query_score"] += QUERY_LEXICAL_RRF_WEIGHT / (QUERY_RRF_K + rank)
    for rank, row in enumerate(term_rows, start=1):
        node_id = str(row["node_id"])
        record = candidates.get(node_id)
        if record is None:
            record = {
                **row,
                "vector_rank": None,
                "lexical_rank": None,
                "retrieval_sources": [],
                "query_score": 0.0,
            }
            candidates[node_id] = record
        record["term_rank"] = rank
        record["term_score"] = round(float(row.get("term_score") or 0.0), 6)
        record["matched_query_terms"] = row.get("matched_query_terms", [])
        record["retrieval_sources"].append("lexical_concept_terms")
        record["query_score"] += QUERY_TERM_RRF_WEIGHT / (QUERY_RRF_K + rank)
    ranked = sorted(
        candidates.values(),
        key=lambda row: (
            -float(row["query_score"]),
            -float(row.get("term_score") or 0.0),
            int(row.get("lexical_rank") or 10**9),
            str(row["node_id"]),
        ),
    )[: max(1, int(limit))]
    for row in ranked:
        row["query_score"] = round(float(row["query_score"]), 8)
        row["retrieval_sources"] = sorted(set(row["retrieval_sources"]))
        row["query_retrieval_version"] = SEMANTIC_QUERY_VERSION
    return ranked


class TextEncoder(Protocol):
    model_name: str
    model_revision: str
    dimensions: int

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        ...


@dataclass
class LocalTransformerEncoder:
    model_path: str | Path
    max_length: int = 192
    torch_threads: int = 8

    def __post_init__(self) -> None:
        self.model_path = Path(self.model_path).resolve()
        if not self.model_path.is_dir():
            raise FileNotFoundError(f"Semantic model not found: {self.model_path}")
        self.model_name = str(self.model_path)
        self.model_revision = model_fingerprint(self.model_path)
        self._lock = threading.RLock()
        self._tokenizer: Any = None
        self._model: Any = None
        self._torch: Any = None
        self.dimensions = 0

    def _load(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import AutoModel, AutoTokenizer

        torch.set_num_threads(max(1, int(self.torch_threads)))
        self._tokenizer = AutoTokenizer.from_pretrained(
            self.model_path,
            local_files_only=True,
        )
        self._model = AutoModel.from_pretrained(
            self.model_path,
            local_files_only=True,
        )
        self._model.eval()
        self._torch = torch
        self.dimensions = int(self._model.config.hidden_size)

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            dimensions = self.dimensions or 0
            return np.empty((0, dimensions), dtype=np.float32)
        with self._lock:
            self._load()
            batch = self._tokenizer(
                list(texts),
                padding=True,
                truncation=True,
                max_length=max(32, int(self.max_length)),
                return_tensors="pt",
            )
            with self._torch.inference_mode():
                hidden = self._model(**batch).last_hidden_state
                mask = batch["attention_mask"].unsqueeze(-1)
                vectors = (hidden * mask).sum(1) / mask.sum(1).clamp(min=1)
                vectors = self._torch.nn.functional.normalize(vectors, p=2, dim=1)
            return vectors.cpu().numpy().astype(np.float32, copy=False)


def model_fingerprint(model_path: str | Path) -> str:
    path = Path(model_path).resolve()
    digest = hashlib.sha256()
    candidates = [
        path / "config.json",
        path / "vocab.txt",
        path / "tokenizer.json",
        path / "pytorch_model.bin",
        path / "model.safetensors",
    ]
    found = False
    for candidate in candidates:
        if not candidate.is_file():
            continue
        found = True
        digest.update(candidate.name.encode("utf-8"))
        with candidate.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    if not found:
        raise FileNotFoundError(f"No model artifacts found under {path}")
    return "local-sha256:" + digest.hexdigest()


def _connect(db_path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if read_only:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        connection = sqlite3.connect(path)
        connection.execute("PRAGMA foreign_keys = ON")
    connection.row_factory = sqlite3.Row
    return connection


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def ensure_semantic_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS paper_embeddings (
          node_id TEXT PRIMARY KEY REFERENCES nodes(node_id) ON DELETE CASCADE,
          model_name TEXT NOT NULL,
          model_revision TEXT NOT NULL,
          content_sha256 TEXT NOT NULL,
          dimensions INTEGER NOT NULL,
          vector_dtype TEXT NOT NULL,
          vector_blob BLOB NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_paper_embeddings_model
          ON paper_embeddings(model_revision, dimensions);
        CREATE TABLE IF NOT EXISTS semantic_index_runs (
          run_id TEXT PRIMARY KEY,
          schema_version TEXT NOT NULL,
          status TEXT NOT NULL,
          model_name TEXT NOT NULL,
          model_revision TEXT NOT NULL,
          max_length INTEGER NOT NULL,
          papers_total INTEGER NOT NULL,
          papers_indexed INTEGER NOT NULL DEFAULT 0,
          papers_skipped INTEGER NOT NULL DEFAULT 0,
          started_at TEXT NOT NULL,
          finished_at TEXT
        );
        """
    )


def _paper_rows(connection: sqlite3.Connection, limit: int = 0) -> list[dict[str, str]]:
    suffix = " LIMIT ?" if limit > 0 else ""
    params: tuple[Any, ...] = (limit,) if limit > 0 else ()
    result: list[dict[str, str]] = []
    for row in connection.execute(
        """
        SELECT node_id, COALESCE(title, label) AS title, properties_json
        FROM nodes
        WHERE node_type='paper'
          AND COALESCE(json_extract(properties_json, '$.lifecycle_status'), 'active') <> 'deleted'
        ORDER BY node_id
        """ + suffix,
        params,
    ):
        try:
            properties = json.loads(row["properties_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            properties = {}
        title = str(row["title"] or "").strip()
        abstract = str(properties.get("abstract") or "").strip()
        text = (title + "\n\n" + abstract[:1600]).strip()
        content_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
        result.append(
            {
                "node_id": str(row["node_id"]),
                "title": title,
                "text": text,
                "content_sha256": content_sha256,
            }
        )
    return result


def semantic_index_status(
    db_path: str | Path,
    *,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    owns_connection = connection is None
    if connection is None:
        connection = _connect(db_path, read_only=True)
    try:
        papers = int(
            connection.execute(
                "SELECT COUNT(*) FROM nodes WHERE node_type='paper' "
                "AND COALESCE(json_extract(properties_json, '$.lifecycle_status'), 'active') <> 'deleted'"
            ).fetchone()[0]
        )
        if not _table_exists(connection, "paper_embeddings"):
            return {
                "schema_version": SEMANTIC_SCHEMA_VERSION,
                "available": False,
                "papers": papers,
                "indexed_papers": 0,
                "coverage_ratio": 0.0,
            }
        row = connection.execute(
            """
            SELECT COUNT(*) AS total, MIN(dimensions) AS min_dimensions,
                   MAX(dimensions) AS max_dimensions, MIN(model_name) AS model_name,
                   MIN(model_revision) AS min_model_revision,
                   MAX(model_revision) AS max_model_revision,
                   MAX(updated_at) AS updated_at
            FROM paper_embeddings
            """
        ).fetchone()
        indexed = int(row["total"] or 0)
        return {
            "schema_version": SEMANTIC_SCHEMA_VERSION,
            "available": (
                indexed > 0
                and row["min_dimensions"] == row["max_dimensions"]
                and row["min_model_revision"] == row["max_model_revision"]
            ),
            "papers": papers,
            "indexed_papers": indexed,
            "coverage_ratio": round(indexed / papers, 6) if papers else 0.0,
            "dimensions": int(row["max_dimensions"] or 0),
            "model_name": row["model_name"] or "",
            "model_revision": row["min_model_revision"] or "",
            "updated_at": row["updated_at"],
        }
    finally:
        if owns_connection:
            connection.close()


def build_semantic_index(
    db_path: str | Path,
    *,
    model_path: str | Path = DEFAULT_MODEL_PATH,
    apply: bool = False,
    batch_size: int = 64,
    max_length: int = 192,
    limit: int = 0,
    force: bool = False,
    torch_threads: int = 8,
    encoder: TextEncoder | None = None,
) -> dict[str, Any]:
    if not 1 <= batch_size <= 512:
        raise ValueError("batch_size must be between 1 and 512")
    connection = _connect(db_path)
    try:
        papers = _paper_rows(connection, limit=max(0, int(limit)))
        existing: dict[str, tuple[str, str]] = {}
        if _table_exists(connection, "paper_embeddings"):
            existing = {
                str(row["node_id"]): (
                    str(row["content_sha256"]),
                    str(row["model_revision"]),
                )
                for row in connection.execute(
                    "SELECT node_id, content_sha256, model_revision FROM paper_embeddings"
                )
            }
        active_ids = {paper["node_id"] for paper in papers}
        stale_embedding_ids = (
            sorted(set(existing) - active_ids) if int(limit) <= 0 else []
        )
        if encoder is None:
            encoder = LocalTransformerEncoder(
                model_path,
                max_length=max_length,
                torch_threads=torch_threads,
            )
        pending = [
            paper
            for paper in papers
            if force
            or existing.get(paper["node_id"])
            != (paper["content_sha256"], encoder.model_revision)
        ]
        report: dict[str, Any] = {
            "schema_version": SEMANTIC_SCHEMA_VERSION,
            "applied": apply,
            "papers_total": len(papers),
            "papers_pending": len(pending),
            "papers_current": len(papers) - len(pending),
            "stale_embeddings": len(stale_embedding_ids),
            "model_name": encoder.model_name,
            "model_revision": encoder.model_revision,
            "max_length": max_length,
            "vector_dtype": "float16",
        }
        if not apply:
            return report

        ensure_semantic_schema(connection)
        started_at = datetime.now(timezone.utc).isoformat()
        connection.execute(
            """
            UPDATE semantic_index_runs
            SET status='interrupted', finished_at=?
            WHERE status='running'
            """,
            (started_at,),
        )
        run_id = "semantic-run:" + uuid.uuid4().hex
        if stale_embedding_ids:
            connection.executemany(
                "DELETE FROM paper_embeddings WHERE node_id=?",
                [(node_id,) for node_id in stale_embedding_ids],
            )
        connection.execute(
            """
            INSERT INTO semantic_index_runs(
              run_id, schema_version, status, model_name, model_revision,
              max_length, papers_total, papers_indexed, papers_skipped, started_at
            ) VALUES (?, ?, 'running', ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                run_id,
                SEMANTIC_SCHEMA_VERSION,
                encoder.model_name,
                encoder.model_revision,
                max_length,
                len(papers),
                len(papers) - len(pending),
                started_at,
            ),
        )
        connection.commit()
        indexed = 0
        for offset in range(0, len(pending), batch_size):
            batch_rows = pending[offset : offset + batch_size]
            vectors = np.asarray(
                encoder.encode([row["text"] for row in batch_rows]),
                dtype=np.float32,
            )
            if vectors.ndim != 2 or vectors.shape[0] != len(batch_rows):
                raise ValueError("Encoder returned an invalid matrix shape")
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            vectors = vectors / np.maximum(norms, 1e-12)
            dimensions = int(vectors.shape[1])
            updated_at = datetime.now(timezone.utc).isoformat()
            connection.executemany(
                """
                INSERT INTO paper_embeddings(
                  node_id, model_name, model_revision, content_sha256,
                  dimensions, vector_dtype, vector_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'float16', ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                  model_name=excluded.model_name,
                  model_revision=excluded.model_revision,
                  content_sha256=excluded.content_sha256,
                  dimensions=excluded.dimensions,
                  vector_dtype=excluded.vector_dtype,
                  vector_blob=excluded.vector_blob,
                  updated_at=excluded.updated_at
                """,
                [
                    (
                        row["node_id"],
                        encoder.model_name,
                        encoder.model_revision,
                        row["content_sha256"],
                        dimensions,
                        np.asarray(vector, dtype=np.float16).tobytes(),
                        updated_at,
                    )
                    for row, vector in zip(batch_rows, vectors, strict=True)
                ],
            )
            indexed += len(batch_rows)
            connection.execute(
                "UPDATE semantic_index_runs SET papers_indexed=? WHERE run_id=?",
                (indexed, run_id),
            )
            connection.commit()
            previous_indexed = indexed - len(batch_rows)
            if indexed and (
                indexed // 1000 > previous_indexed // 1000
                or indexed == len(pending)
            ):
                print(
                    json.dumps(
                        {"semantic_index_progress": indexed, "pending": len(pending)},
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                    flush=True,
                )
        finished_at = datetime.now(timezone.utc).isoformat()
        connection.execute(
            """
            UPDATE semantic_index_runs
            SET status='completed', papers_indexed=?, finished_at=?
            WHERE run_id=?
            """,
            (indexed, finished_at, run_id),
        )
        connection.commit()
        report.update(
            {
                "run_id": run_id,
                "papers_indexed": indexed,
                "dimensions": int(
                    encoder.dimensions
                    or semantic_index_status(db_path, connection=connection).get("dimensions", 0)
                ),
                "finished_at": finished_at,
                "status": semantic_index_status(db_path, connection=connection),
            }
        )
        return report
    except Exception:
        if _table_exists(connection, "semantic_index_runs"):
            connection.execute(
                "UPDATE semantic_index_runs SET status='failed', finished_at=? WHERE status='running'",
                (datetime.now(timezone.utc).isoformat(),),
            )
            connection.commit()
        raise
    finally:
        connection.close()


class SemanticPaperIndex:
    def __init__(
        self,
        db_path: str | Path,
        *,
        model_path: str | Path = DEFAULT_MODEL_PATH,
        encoder: TextEncoder | None = None,
        max_length: int = 192,
        torch_threads: int = 8,
    ) -> None:
        self.db_path = Path(db_path).resolve()
        self.encoder = encoder or LocalTransformerEncoder(
            model_path,
            max_length=max_length,
            torch_threads=torch_threads,
        )
        self._lock = threading.RLock()
        self._node_ids: list[str] = []
        self._matrix = np.empty((0, 0), dtype=np.float32)
        self._signature: tuple[int, str] | None = None

    def _load_matrix(self, connection: sqlite3.Connection) -> None:
        if not _table_exists(connection, "paper_embeddings"):
            raise RuntimeError("Semantic paper index is not built")
        signature_row = connection.execute(
            "SELECT COUNT(*) AS total, COALESCE(MAX(updated_at),'') AS updated_at FROM paper_embeddings"
        ).fetchone()
        signature = (int(signature_row["total"]), str(signature_row["updated_at"]))
        if self._signature == signature and self._node_ids:
            return
        rows = connection.execute(
            """
            SELECT node_id, dimensions, vector_dtype, vector_blob
            FROM paper_embeddings
            WHERE model_revision=?
            ORDER BY node_id
            """,
            (self.encoder.model_revision,),
        ).fetchall()
        if not rows:
            raise RuntimeError("Semantic index model revision does not match configured encoder")
        dimensions = int(rows[0]["dimensions"])
        vectors = []
        node_ids = []
        for row in rows:
            if int(row["dimensions"]) != dimensions or row["vector_dtype"] != "float16":
                raise RuntimeError("Semantic index contains incompatible vector rows")
            vector = np.frombuffer(row["vector_blob"], dtype=np.float16).astype(np.float32)
            if vector.size != dimensions:
                raise RuntimeError(f"Invalid semantic vector for {row['node_id']}")
            vectors.append(vector)
            node_ids.append(str(row["node_id"]))
        self._node_ids = node_ids
        self._matrix = np.vstack(vectors)
        norms = np.linalg.norm(self._matrix, axis=1, keepdims=True)
        self._matrix /= np.maximum(norms, 1e-12)
        self._signature = signature

    def status(self, *, connection: sqlite3.Connection | None = None) -> dict[str, Any]:
        return semantic_index_status(self.db_path, connection=connection)

    def search_text(
        self,
        query: str,
        *,
        limit: int = 20,
        connection: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        query = " ".join(query.split())
        if not query:
            raise ValueError("query must not be empty")
        vector = np.asarray(self.encoder.encode([query])[0], dtype=np.float32)
        vector /= max(float(np.linalg.norm(vector)), 1e-12)
        return self._search_vector(vector, limit=limit, connection=connection)

    def search_query(
        self,
        query: str,
        *,
        limit: int = 20,
        connection: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Fuse exact/full-text matches with vector recall for user-facing search."""

        normalized = " ".join(query.split())
        if not normalized:
            raise ValueError("query must not be empty")
        owns_connection = connection is None
        if connection is None:
            connection = _connect(self.db_path, read_only=True)
        try:
            # Keep the candidate pool stable for normal UI/evaluation limits so
            # requesting more rows cannot reorder an already returned prefix.
            candidate_limit = max(QUERY_CANDIDATE_POOL, int(limit))
            channels = self.query_candidate_channels(
                normalized,
                limit=candidate_limit,
                connection=connection,
            )
            return fuse_query_candidates(
                channels["semantic_vector"],
                channels["lexical_fulltext"],
                channels["lexical_concept_terms"],
                limit=limit,
            )
        finally:
            if owns_connection:
                connection.close()

    def query_candidate_channels(
        self,
        query: str,
        *,
        limit: int = 20,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Return independent retrieval channels for pooling and audit."""

        normalized = " ".join(query.split())
        if not normalized:
            raise ValueError("query must not be empty")
        owns_connection = connection is None
        if connection is None:
            connection = _connect(self.db_path, read_only=True)
        try:
            bounded_limit = max(1, int(limit))
            return {
                "semantic_vector": self.search_text(
                    normalized,
                    limit=bounded_limit,
                    connection=connection,
                ),
                "lexical_fulltext": self._lexical_query_rows(
                    connection, normalized, limit=bounded_limit
                ),
                "lexical_concept_terms": self._lexical_term_rows(
                    connection,
                    expanded_query_terms(normalized),
                    limit=bounded_limit,
                ),
            }
        finally:
            if owns_connection:
                connection.close()

    @staticmethod
    def _lexical_term_rows(
        connection: sqlite3.Connection,
        terms: list[str],
        *,
        limit: int,
    ) -> list[dict[str, Any]]:
        terms = terms[:24]
        if not terms:
            return []
        score_parts: list[str] = []
        where_parts: list[str] = []
        score_parameters: list[Any] = []
        where_parameters: list[Any] = []
        for index, term in enumerate(terms):
            is_full_query = index == 0
            base_weight = min(16.0, max(3.0, len(term) * 2.0))
            if is_full_query:
                base_weight += 10.0
            score_parts.append(
                "(CASE WHEN instr(COALESCE(title,label),?)>0 THEN ? ELSE 0 END + "
                "CASE WHEN instr(COALESCE(json_extract(properties_json,'$.abstract'),''),?)>0 THEN ? ELSE 0 END)"
            )
            score_parameters.extend((term, base_weight, term, max(1.0, base_weight * 0.28)))
            where_parts.append(
                "(instr(COALESCE(title,label),?)>0 OR "
                "instr(COALESCE(json_extract(properties_json,'$.abstract'),''),?)>0)"
            )
            where_parameters.extend((term, term))
        rows = connection.execute(
            f"""
            SELECT node_id,node_type,label,title,year,source,source_url,
                   COALESCE(json_extract(properties_json,'$.abstract'),'') AS matched_abstract,
                   ({' + '.join(score_parts)}) AS term_score
            FROM nodes
            WHERE node_type='paper'
              AND COALESCE(json_extract(properties_json,'$.lifecycle_status'),'active')<>'deleted'
              AND ({' OR '.join(where_parts)})
            ORDER BY term_score DESC,year DESC,node_id
            LIMIT ?
            """,
            (*score_parameters, *where_parameters, max(1, int(limit))),
        ).fetchall()
        output: list[dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            haystack = f"{record.get('title') or record.get('label') or ''} {record.pop('matched_abstract', '')}"
            record["matched_query_terms"] = [term for term in terms if term in haystack]
            output.append(record)
        return output

    @staticmethod
    def _lexical_query_rows(
        connection: sqlite3.Connection,
        query: str,
        *,
        limit: int,
    ) -> list[dict[str, Any]]:
        pattern = f"%{query}%"
        if len(query.replace(" ", "")) >= 3 and _table_exists(connection, "paper_fts"):
            fts_query = '"' + query.replace('"', '""') + '"'
            try:
                return [
                    dict(row)
                    for row in connection.execute(
                        """
                        SELECT node.node_id, node.node_type, node.label, node.title,
                               node.year, node.source, node.source_url,
                               bm25(paper_fts, 0.0, 6.0, 1.0) AS lexical_score
                        FROM paper_fts AS search
                        JOIN nodes AS node ON node.node_id=search.node_id
                        WHERE paper_fts MATCH ?
                        ORDER BY CASE
                                   WHEN node.title=? OR node.label=? THEN 0
                                   WHEN node.title LIKE ? OR node.label LIKE ? THEN 1
                                   ELSE 2
                                 END,
                                 lexical_score, node.year DESC, node.node_id
                        LIMIT ?
                        """,
                        (fts_query, query, query, pattern, pattern, limit),
                    )
                ]
            except sqlite3.OperationalError:
                pass
        return [
            dict(row)
            for row in connection.execute(
                """
                SELECT node_id, node_type, label, title, year, source, source_url
                FROM nodes
                WHERE node_type='paper'
                  AND (title LIKE ? OR label LIKE ? OR properties_json LIKE ?)
                ORDER BY CASE
                           WHEN title=? OR label=? THEN 0
                           WHEN title LIKE ? OR label LIKE ? THEN 1
                           ELSE 2
                         END,
                         year DESC, node_id
                LIMIT ?
                """,
                (pattern, pattern, pattern, query, query, pattern, pattern, limit),
            )
        ]

    def similar_papers(
        self,
        paper_id: str,
        *,
        limit: int = 20,
        connection: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        owns_connection = connection is None
        if connection is None:
            connection = _connect(self.db_path, read_only=True)
        try:
            row = connection.execute(
                "SELECT dimensions, vector_dtype, vector_blob FROM paper_embeddings WHERE node_id=?",
                (paper_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Paper embedding not found: {paper_id}")
            vector = np.frombuffer(row["vector_blob"], dtype=np.float16).astype(np.float32)
            results = self._search_vector(
                vector,
                limit=limit + 1,
                connection=connection,
            )
            return [row for row in results if row["node_id"] != paper_id][:limit]
        finally:
            if owns_connection:
                connection.close()

    def _search_vector(
        self,
        vector: np.ndarray,
        *,
        limit: int,
        connection: sqlite3.Connection | None,
    ) -> list[dict[str, Any]]:
        owns_connection = connection is None
        if connection is None:
            connection = _connect(self.db_path, read_only=True)
        try:
            with self._lock:
                self._load_matrix(connection)
                if vector.size != self._matrix.shape[1]:
                    raise RuntimeError("Query vector dimensions do not match semantic index")
                scores = self._matrix @ vector.astype(np.float32, copy=False)
                count = min(max(1, int(limit)), len(scores))
                if count == len(scores):
                    candidate_indices = np.arange(len(scores))
                else:
                    candidate_indices = np.argpartition(scores, -count)[-count:]
                ordered = candidate_indices[np.argsort(scores[candidate_indices])[::-1]]
                selected = [
                    (self._node_ids[int(index)], float(scores[int(index)]))
                    for index in ordered
                ]
            placeholders = ",".join("?" for _ in selected)
            paper_rows = {
                str(row["node_id"]): dict(row)
                for row in connection.execute(
                    f"""
                    SELECT node_id, node_type, label, title, year, source, source_url
                    FROM nodes WHERE node_id IN ({placeholders})
                    """,
                    [node_id for node_id, _score in selected],
                )
            }
            return [
                {
                    **paper_rows[node_id],
                    "semantic_score": round(score, 6),
                    "semantic_model_revision": self.encoder.model_revision,
                }
                for node_id, score in selected
                if node_id in paper_rows
            ]
        finally:
            if owns_connection:
                connection.close()
