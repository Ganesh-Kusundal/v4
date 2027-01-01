"""Query guard tests — read-only enforcement, caps, truncation."""

from __future__ import annotations

import pytest

from duck_analytics.query import QueryNotAllowedError


class TestGuards:
    @pytest.mark.parametrize(
        "sql",
        [
            "INSERT INTO ohlcv VALUES (1)",
            "DELETE FROM ohlcv",
            "CREATE TABLE t(a int)",
            "DROP VIEW ohlcv",
            "ATTACH 'x.db' AS x",
            "COPY ohlcv TO '/tmp/out.csv'",
            "INSTALL httpfs",
            "PRAGMA database_list",
            "SET threads=8",
            "CALL dbgen()",
        ],
    )
    def test_forbidden_statements_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError):
            service.execute(sql)

    def test_multi_statement_rejected(self, service):
        with pytest.raises(QueryNotAllowedError):
            service.execute("SELECT 1; SELECT 2")

    def test_select_allowed(self, service):
        res = service.execute("SELECT count(*) AS n FROM ohlcv WHERE symbol='TCS'")
        assert res.rows[0][0] > 0
        assert not res.truncated

    def test_with_allowed(self, service):
        res = service.execute("WITH c AS (SELECT 1 AS x) SELECT sum(x) FROM c")
        assert res.rows[0][0] == 1


class TestCaps:
    def test_server_limit_appended(self, service):
        # 6 fixture days x 30 bars for TCS; ask as if unlimited — cap at 10.
        res = service.execute("SELECT ts FROM ohlcv WHERE symbol='TCS'", limit=10)
        assert res.row_count == 10
        assert res.truncated is True
        # cap+1 proves truncation without a second full scan; the exact total
        # is reported unknown (None) rather than doubling lock hold time.
        assert res.total_row_count is None

    def test_limit_ceiling_enforced(self, service):
        res = service.execute("SELECT ts FROM ohlcv", limit=10**9)
        assert res.row_count <= 50_000

    def test_user_limit_cannot_bypass_service_cap(self, service):
        res = service.execute("SELECT ts FROM ohlcv LIMIT 100", limit=2)
        assert res.row_count == 2
        assert res.truncated is True

    def test_elapsed_and_columns(self, service):
        res = service.execute("SELECT symbol, close FROM ohlcv LIMIT 3")
        assert res.columns == ["symbol", "close"]
        assert res.elapsed_ms >= 0.0


class TestLiteralGuard:
    def test_forbidden_word_inside_string_literal_allowed(self, service):
        # 'DROP' as DATA must not trip the statement guard.
        res = service.execute("SELECT count(*) AS n FROM ohlcv WHERE symbol='DROP'")
        assert res.rows[0][0] == 0

    def test_real_statement_still_rejected(self, service):
        with pytest.raises(QueryNotAllowedError):
            service.execute("SELECT 1; DROP VIEW ohlcv")


class TestTimeout:
    def test_long_query_interrupted(self, catalog, tmp_path):
        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        cfg = AnalyticsConfig(base_path=tmp_path / "missing", statement_timeout_s=0.2)
        svc = QueryService(catalog, cfg)
        with pytest.raises(Exception) as ei:
            svc.execute(
                "WITH RECURSIVE t(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM t) "
                "SELECT sum(x) FROM t"  # infinite recursion → interrupted
            )
        assert (
            "interrupt" in str(ei.value).lower()
            or "timed out" in str(ei.value).lower()
            or "INTERRUPTED" in str(ei.value)
        )

    def test_timeout_raises_query_timeout_error(self, catalog, tmp_path):
        from duck_analytics import QueryTimeoutError
        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        cfg = AnalyticsConfig(base_path=tmp_path / "missing", statement_timeout_s=0.2)
        svc = QueryService(catalog, cfg)
        with pytest.raises(QueryTimeoutError, match="timed out"):
            svc.execute(
                "WITH RECURSIVE t(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM t) "
                "SELECT sum(x) FROM t"
            )

    def test_transient_tprotocol_error_retries_once(self, tmp_path):
        import threading

        import duckdb

        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        class _FakeRelation:
            description = [("x",)]

            def fetchall(self):
                return [(42,)]

        class _FakeConn:
            def __init__(self, errors: list[Exception]) -> None:
                self._errors = list(errors)
                self.calls = 0

            def execute(self, sql, args):
                self.calls += 1
                if self._errors:
                    raise self._errors.pop(0)
                return _FakeRelation()

            def interrupt(self):
                pass

        class _FakeCat:
            def __init__(self, conn: _FakeConn) -> None:
                self.connection = conn
                self.execution_lock = threading.RLock()
                self.dataset_fingerprint = "fp-1"

        conn = _FakeConn([duckdb.Error("TProtocolException: Invalid data")])
        svc = QueryService(_FakeCat(conn), AnalyticsConfig(base_path=tmp_path / "missing"))
        res = svc.execute("SELECT 1 AS x")
        assert conn.calls == 2
        assert res.rows == [(42,)]

        conn2 = _FakeConn([duckdb.Error("don't know what type")])
        svc2 = QueryService(_FakeCat(conn2), AnalyticsConfig(base_path=tmp_path / "missing"))
        res2 = svc2.execute("SELECT 1 AS x")
        assert conn2.calls == 2
        assert res2.rows == [(42,)]

    def test_include_fingerprint_false_skips_dataset_fingerprint(self, tmp_path):
        import threading

        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        class _FakeRelation:
            description = [("x",)]

            def fetchall(self):
                return [(7,)]

        class _FakeConn:
            def execute(self, sql, args):
                return _FakeRelation()

            def interrupt(self):
                pass

        class _ExplodingFingerprintCat:
            def __init__(self) -> None:
                self.connection = _FakeConn()
                self.execution_lock = threading.RLock()
                self.fp_calls = 0

            @property
            def dataset_fingerprint(self) -> str:
                self.fp_calls += 1
                raise AssertionError("dataset_fingerprint must not be accessed")

        cat = _ExplodingFingerprintCat()
        svc = QueryService(cat, AnalyticsConfig(base_path=tmp_path / "missing"))
        res = svc.execute("SELECT 1 AS x", include_fingerprint=False)
        assert res.dataset_fingerprint == ""
        assert cat.fp_calls == 0


class TestPointInTimeFlag:
    def test_raw_queries_are_not_verified_safe(self, service):
        res = service.execute("SELECT 1")
        assert res.point_in_time_safe is False

    def test_strict_query_rejects_truncated_results(self, service):
        with pytest.raises(QueryNotAllowedError, match="truncated"):
            service.execute("SELECT ts FROM ohlcv", limit=2, require_complete=True)

    def test_result_contains_dataset_provenance(self, service):
        res = service.execute("SELECT 1")
        assert res.dataset_fingerprint


class TestFileReadGuard:
    """Phase 0: arbitrary file-read hole must be closed."""

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT * FROM read_csv_auto('/etc/passwd')",
            "SELECT * FROM read_parquet('/etc/shadow')",
            "SELECT * FROM read_json('/etc/passwd')",
            "SELECT * FROM sniff_csv('/etc/passwd')",
            "SELECT * FROM glob('/etc/*')",
        ],
    )
    def test_file_read_functions_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError):
            service.execute(sql)

    def test_foreign_table_rejected(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute("SELECT * FROM pg_tables")

    def test_allowed_tables_accepted(self, service):
        # ohlcv and ohlcv_raw must still work
        res = service.execute("SELECT count(*) FROM ohlcv LIMIT 1")
        assert res.rows[0][0] >= 0


class TestTableAllowlistDepth:
    """FROM/JOIN targets are validated at every paren depth + quoted paths."""

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT * FROM (SELECT * FROM information_schema.tables) t",
            "SELECT count(*) FROM ohlcv JOIN (SELECT * FROM pg_tables) p ON true",
            "WITH c AS (SELECT * FROM pg_tables) SELECT count(*) FROM c",
            "SELECT * FROM (SELECT * FROM (SELECT * FROM pg_tables) t) u",
            "SELECT count(*) FROM ohlcv WHERE EXISTS (SELECT 1 FROM pg_tables)",
        ],
    )
    def test_subquery_foreign_table_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    def test_quoted_parquet_path_rejected(self, service, lake):
        path = next(lake.rglob("data.parquet"))
        with pytest.raises(QueryNotAllowedError, match="quoted-string"):
            service.execute(f"SELECT count(*) FROM '{path}'")

    def test_quoted_path_inside_subquery_rejected(self, service, lake):
        path = next(lake.rglob("data.parquet"))
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(f"SELECT count(*) FROM (SELECT * FROM '{path}') t")

    def test_quoted_path_inside_cte_rejected(self, service, lake):
        path = next(lake.rglob("data.parquet"))
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(f"WITH c AS (SELECT * FROM '{path}') SELECT count(*) FROM c")

    def test_subquery_over_allowed_table_still_works(self, service):
        res = service.execute("SELECT count(*) FROM (SELECT * FROM ohlcv) t")
        assert res.rows[0][0] > 0

    def test_join_subquery_over_allowed_table_still_works(self, service):
        res = service.execute(
            "SELECT count(*) FROM ohlcv o JOIN (SELECT DISTINCT symbol FROM ohlcv) s USING (symbol)"
        )
        assert res.rows[0][0] > 0


class TestGuardBypassesRound1:
    """Reviewer-executed bypasses: comma joins, comment gluing, TABLE terms."""

    def test_spaced_comma_join_foreign_table_rejected(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute("SELECT count(*) FROM ohlcv , information_schema.tables")

    def test_spaced_comma_join_quoted_path_rejected(self, service, lake):
        path = next(lake.rglob("data.parquet"))
        with pytest.raises(QueryNotAllowedError, match="quoted-string"):
            service.execute(f"SELECT count(*) FROM ohlcv , '{path}'")

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT * FROM/**/pg_tables",
            "SELECT count(*) FROM ohlcv JOIN/**/pg_tables ON true",
        ],
    )
    def test_comment_glued_from_join_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT count(*) FROM ( /*x*/ SELECT * FROM information_schema.tables) t",
            "( /*x*/ SELECT * FROM information_schema.tables)",
        ],
    )
    def test_comment_first_paren_foreign_table_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT * FROM pg_tables /* WITH pg_tables AS (SELECT 1 AS x) */",
            "SELECT * FROM pg_tables /* , pg_tables AS (SELECT 1 AS x) */",
        ],
    )
    def test_fake_cte_in_comment_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT count(*) FROM (TABLE information_schema.tables) t",
            "SELECT count(*) FROM ohlcv WHERE EXISTS (TABLE information_schema.tables)",
        ],
    )
    def test_table_term_foreign_table_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    def test_extract_from_allowed(self, service):
        res = service.execute("SELECT EXTRACT(year FROM ts) AS y FROM ohlcv LIMIT 1")
        assert res.rows[0][0] == 2026

    def test_subquery_over_allowed_table_allowed(self, service):
        res = service.execute("SELECT count(*) FROM (SELECT * FROM ohlcv) t")
        assert res.rows[0][0] > 0

    def test_spaced_comma_join_allowlisted_allowed(self, service):
        res = service.execute("SELECT count(*) FROM ohlcv , ohlcv_raw")
        assert res.rows[0][0] > 0

    def test_apostrophe_in_line_comment_does_not_hide_comma_join(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute("SELECT count(*) FROM ohlcv -- don't\n, pg_tables WHERE symbol='TCS'")

    def test_apostrophe_in_line_comment_legit_query_allowed(self, service):
        res = service.execute(
            "SELECT count(*) AS n FROM ohlcv -- don't drop anything\nWHERE symbol='TCS'"
        )
        assert res.rows[0][0] > 0

    def test_table_term_allowlisted_allowed(self, service):
        res = service.execute("SELECT count(*) FROM (TABLE ohlcv) t")
        assert res.rows[0][0] > 0


class TestGuardBypassesRound2:
    """Double-quoted identifiers are opaque: nothing inside ``"…"`` may
    swallow, split, or fabricate guard-visible syntax."""

    def test_line_comment_marker_inside_quoted_alias_does_not_hide_join(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute('SELECT count(*) FROM ohlcv AS "x--y" , information_schema.tables')

    def test_block_comment_marker_inside_quoted_alias_does_not_hide_join(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(
                'SELECT count(*) FROM ohlcv AS "x/*y" , information_schema.tables /*z*/'
            )

    def test_line_comment_marker_inside_quoted_alias_does_not_hide_quoted_path(self, service, lake):
        path = next(lake.rglob("data.parquet"))
        with pytest.raises(QueryNotAllowedError, match="quoted-string"):
            service.execute(f"SELECT count(*) FROM ohlcv AS \"x--y\" , '{path}'")

    def test_fake_cte_inside_quoted_alias_info_schema_rejected(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute('SELECT * FROM information_schema.tables AS "a, tables AS (b"')

    def test_fake_cte_inside_quoted_alias_pg_tables_rejected(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute('SELECT * FROM pg_tables AS "a, pg_tables AS (b"')

    def test_apostrophe_inside_quoted_alias_does_not_hide_join(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(
                'SELECT count(*) FROM ohlcv AS "don\'t" , '
                "information_schema.tables WHERE symbol='TCS'"
            )

    def test_dollar_quoted_apostrophe_does_not_hide_join(self, service):
        # DuckDB $$…$$ strings are real: an apostrophe inside one must not
        # open a phantom literal in the guard.
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute("SELECT $$x'$$ AS s FROM ohlcv, pg_tables")

    def test_e_string_escaped_quote_does_not_hide_join(self, service):
        # DuckDB E'…\'…' escapes are real the same way.
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(r"SELECT E'x\'y' FROM ohlcv, pg_tables")

    def test_unicode_dollar_tag_does_not_hide_join(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute("SELECT $café$x'$café$ AS s FROM ohlcv, pg_tables")

    def test_dollar_quoted_path_after_comma_rejected(self, service, lake):
        path = next(lake.rglob("data.parquet"))
        # DuckDB 2.x rejects a dollar-quoted table source in the parser itself.
        with pytest.raises(QueryNotAllowedError, match="quoted-string|only SELECT/WITH"):
            service.execute(f"SELECT count(*) FROM ohlcv , $${path}$$")

    @pytest.mark.parametrize(
        "sql",
        [
            'SELECT * FROM "information_schema"."tables"',
            'SELECT * FROM "pg_tables"',
        ],
    )
    def test_quoted_foreign_table_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    def test_legit_quoted_alias_allowed(self, service):
        res = service.execute("SELECT count(*) AS n FROM ohlcv AS \"my alias\" WHERE symbol='TCS'")
        assert res.rows[0][0] > 0

    def test_quoted_column_identifier_allowed(self, service):
        res = service.execute('SELECT "close" FROM ohlcv LIMIT 1')
        assert res.columns == ["close"]
        assert len(res.rows) == 1

    def test_quoted_allowlisted_view_allowed(self, service):
        res = service.execute('SELECT count(*) FROM "ohlcv"')
        assert res.rows[0][0] > 0

    def test_quoted_identifier_escape_alias_allowed(self, service):
        res = service.execute('SELECT count(*) AS n FROM ohlcv AS "a""b"')
        assert res.rows[0][0] > 0

    def test_quoted_cte_name_allowed(self, service):
        res = service.execute('WITH "c" AS (SELECT * FROM ohlcv) SELECT count(*) FROM "c"')
        assert res.rows[0][0] > 0

    def test_dollar_quoted_literal_allowed(self, service):
        res = service.execute("SELECT count(*) AS n FROM ohlcv WHERE symbol = $$TCS$$")
        assert res.rows[0][0] > 0

    def test_e_string_literal_allowed(self, service):
        res = service.execute(r"SELECT E'x\'y' AS s FROM ohlcv LIMIT 1")
        assert res.rows[0][0] == "x'y"


class TestPatternsDateInjection:
    def test_quote_bearing_end_rejected(self, service):
        from duck_analytics.patterns import load_daily_closes

        with pytest.raises(ValueError):
            load_daily_closes(service, end="2026-08-05' OR '1'='1", min_history=1)

    def test_legit_end_still_bounds(self, service):
        from duck_analytics.patterns import load_daily_closes

        df, dates = load_daily_closes(service, end="2026-08-05", min_history=1)
        assert dates == ["2026-08-05"]
        assert sorted(df["symbol"].unique()) == ["RELIANCE", "TCS"]


class TestCountTimeout:
    def test_truncated_count_rerun_is_time_bounded(self, catalog, lake):
        # The limited execution returns after 2 rows; the true-count re-run
        # must enumerate the whole cross join. It must be interrupted by the
        # same statement timeout (total reported unknown), not run unbounded
        # inside the execution lock.
        import time

        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        cfg = AnalyticsConfig(base_path=lake, statement_timeout_s=0.2)
        svc = QueryService(catalog, cfg)
        start = time.perf_counter()
        res = svc.execute(
            "SELECT a.symbol FROM ohlcv a CROSS JOIN ohlcv b CROSS JOIN ohlcv c "
            "WHERE sin(sin(sin(a.close * b.close * c.close))) > -2.0",
            limit=2,
        )
        elapsed = time.perf_counter() - start
        assert res.truncated is True
        assert res.total_row_count is None
        assert elapsed < 5.0


class TestParserGuardMultiStatement:
    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT 1; SELECT 2",
            "SELECT 1;SELECT 2;",
            "SELECT 1;\n-- gap\nSELECT 2",
            "SELECT 1; /* x */ DROP VIEW ohlcv",
            "SELECT 1; ATTACH 'x.db'",
            "SELECT 1;;SELECT 2",
        ],
    )
    def test_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError):
            service.execute(sql)

    def test_single_trailing_semicolon_allowed(self, service):
        assert service.execute("SELECT 1;").rows == [(1,)]

    def test_semicolon_inside_literal_is_data(self, service):
        assert service.execute("SELECT 'a;b'").rows == [("a;b",)]


class TestParserGuardComments:
    @pytest.mark.parametrize(
        "sql",
        [
            "/**/DROP VIEW ohlcv",
            "-- x\nDROP VIEW ohlcv",
            "/* SELECT */ DROP VIEW ohlcv",
            "SELECT/**/*/**/FROM/**/read_csv('x.csv')",
            "SELECT * FROM ohlcv -- ok\n, pg_tables",
            "SELECT * FROM ohlcv /* ; */ ; DROP VIEW ohlcv",
            "SELECT 1 /* unterminated ; DROP VIEW ohlcv",
        ],
    )
    def test_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError):
            service.execute(sql)

    def test_comment_text_is_inert(self, service):
        sql = "SELECT 1 /* ; DROP VIEW ohlcv; read_csv('x') */ -- FROM pg_tables"
        assert service.execute(sql).rows == [(1,)]


class TestParserGuardFileReaders:
    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT * FROM read_csv('/etc/passwd')",
            "SELECT * FROM read_csv_auto('/etc/passwd')",
            "SELECT * FROM read_text('/etc/passwd')",
            "SELECT * FROM read_blob('/etc/passwd')",
            "SELECT * FROM read_json('x.json')",
            "SELECT * FROM read_ndjson('x.json')",
            "SELECT * FROM read_ndjson_objects('x.json')",
            "SELECT * FROM parquet_scan('x.parquet')",
            "SELECT * FROM parquet_metadata('x.parquet')",
            "SELECT * FROM parquet_schema('x.parquet')",
            "SELECT * FROM parquet_file_metadata('x.parquet')",
            "SELECT * FROM glob('/*')",
            "SELECT * FROM sniff_csv('x.csv')",
            "SELECT * FROM 'data.csv'",
            'SELECT * FROM "data.csv"',
            "SELECT * FROM '/tmp/x.parquet'",
            "SELECT * FROM ohlcv, LATERAL read_text('/etc/passwd')",
            "SELECT * FROM query_table('pg_tables')",
            "SELECT * FROM query('SELECT 1')",
            "SELECT * FROM duckdb_settings()",
            "SELECT * FROM duckdb_secrets()",
            "SELECT * FROM duckdb_views()",
            "SELECT * FROM range(5)",
            "SELECT * FROM (SHOW TABLES)",
            "SELECT * FROM ohlcv WHERE symbol IN (SELECT column0 FROM read_csv('x'))",
            "SELECT (SELECT count(*) FROM read_text('/etc/passwd'))",
            "WITH x AS (SELECT * FROM read_csv('x')) SELECT 1",
            "SELECT * FROM main.pg_tables",
            "SELECT * FROM information_schema.tables",
            "SELECT * FROM memory.main.ohlcv",
            "SELECT getenv('HOME')",
            "SELECT current_setting('home_directory')",
            "SELECT * FROM ohlcv WHERE symbol = getenv('SECRET')",
            "SELECT write_log('forged log line')",
        ],
    )
    def test_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError):
            service.execute(sql)

    def test_cte_scope_does_not_launder_real_table(self, service):
        # `pg_tables` is a CTE only inside the second subquery; the outer
        # reference is the real catalog table.
        with pytest.raises(QueryNotAllowedError):
            service.execute(
                "SELECT * FROM pg_tables, (WITH pg_tables AS (SELECT 1) SELECT * FROM pg_tables) z"
            )

    def test_cte_body_cannot_see_later_cte(self, service):
        with pytest.raises(QueryNotAllowedError):
            service.execute(
                "WITH a AS (SELECT * FROM pg_tables), pg_tables AS (SELECT 1) SELECT * FROM a"
            )

    def test_legit_shapes_still_work(self, service):
        for sql in (
            "SELECT count(*) FROM ohlcv o ASOF JOIN ohlcv p "
            "ON o.symbol = p.symbol AND o.ts >= p.ts",
            "SELECT * FROM (VALUES (1), (2)) v(x)",
            "WITH a AS (SELECT 1 x), b AS (SELECT x FROM a) SELECT * FROM b",
            "FROM ohlcv SELECT count(*)",
            "SELECT unnest([1, 2])",
        ):
            service.execute(sql)


class TestParserGuardStatementKinds:
    @pytest.mark.parametrize(
        "sql",
        [
            "ATTACH 'x.db' AS x",
            "DETACH x",
            "COPY (SELECT 1) TO '/tmp/o.csv'",
            "EXPORT DATABASE '/tmp/exp'",
            "IMPORT DATABASE '/tmp/exp'",
            "INSTALL httpfs",
            "LOAD httpfs",
            "PRAGMA database_list",
            "SET memory_limit='100GB'",
            "RESET memory_limit",
            "USE memory",
            "DESCRIBE ohlcv",
            "SHOW TABLES",
            "EXPLAIN SELECT 1",
            "SUMMARIZE ohlcv",
            "CHECKPOINT",
            "VACUUM",
            "BEGIN",
            "CREATE TABLE t AS SELECT 1",
            "CREATE MACRO m() AS 1",
            "WITH x AS (SELECT 1) INSERT INTO ohlcv SELECT * FROM x",
            "UPDATE ohlcv SET close = 0",
            "DELETE FROM ohlcv",
            "CALL pragma_version()",
            "",
            "   ",
            "-- only a comment",
            "SELECT",
        ],
    )
    def test_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError):
            service.execute(sql)


class TestResourceCaps:
    def test_memory_limit_applied_to_connection(self, catalog):
        (val,) = catalog.connection.execute("SELECT current_setting('memory_limit')").fetchone()
        assert "GiB" in val or "MiB" in val  # not the host default (80% RAM)

    def test_extension_autoload_and_autoinstall_disabled(self, catalog):
        # Agent SQL naming an unknown function must error, not download an
        # extension binary from the extension repository.
        for setting in ("autoload_known_extensions", "autoinstall_known_extensions"):
            (val,) = catalog.connection.execute(
                f"SELECT current_setting('{setting}')"
            ).fetchone()
            assert val in (False, 0, "false", "0", "off"), (setting, val)

    def test_row_cap_applies_when_user_limit_is_larger(self, service):
        res = service.execute("SELECT ts FROM ohlcv LIMIT 100000", limit=3)
        assert res.row_count == 3 and res.truncated

    def test_oversized_statement_rejected(self, service):
        with pytest.raises(QueryNotAllowedError):
            service.execute("SELECT 1 /* " + "x" * 200_000 + " */")


class TestLiveDeltaCatalog:
    def test_catalog_unions_ohlcv_live_preserving_schema_and_guards(self, lake):
        import pandas as pd

        from duck_analytics.catalog import DuckDBCatalog
        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        live_dir = lake.parent / "ohlcv_live" / "date=2026-08-06"
        live_dir.mkdir(parents=True)
        pd.DataFrame(
            [
                {
                    "symbol": "TCS",
                    "exchange": "NSE",
                    "kind": "equity",
                    "timeframe": "1m",
                    "timestamp": pd.Timestamp("2026-08-06 09:20:00"),
                    "open": 4000.0,
                    "high": 4010.0,
                    "low": 3995.0,
                    "close": 4005.0,
                    "volume": 123,
                }
            ]
        ).to_parquet(live_dir / "minute=0920.parquet", index=False)

        with DuckDBCatalog(AnalyticsConfig(base_path=lake)) as cat:
            schema = dict(cat.schema_of("ohlcv_raw"))
            assert schema["symbol"] == "VARCHAR"
            assert schema["year"] == "BIGINT"
            assert schema["month"] == "BIGINT"
            assert schema["ts"] == "TIMESTAMP"
            svc = QueryService(cat, AnalyticsConfig(base_path=lake))
            res = svc.execute(
                "SELECT symbol, year, month, close FROM ohlcv "
                "WHERE symbol='TCS' AND year=2026 AND month=8 "
                "AND ts = TIMESTAMP '2026-08-06 09:20:00'"
            )
            assert res.rows == [("TCS", 2026, 8, 4005.0)]

    def test_dataset_fingerprint_ignores_vanished_file(self, lake, monkeypatch):
        import os

        from duck_analytics.catalog import DuckDBCatalog
        from duck_analytics.config import AnalyticsConfig

        live_dir = lake.parent / "ohlcv_live" / "date=2026-08-06"
        live_dir.mkdir(parents=True)
        vanished = live_dir / "minute=0920.parquet"
        vanished.write_bytes(b"placeholder")

        real_stat = os.stat

        def flaky_stat(path, *args, **kwargs):
            if str(path) == str(vanished):
                raise FileNotFoundError(path)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", flaky_stat)
        with DuckDBCatalog(AnalyticsConfig(base_path=lake)) as cat:
            fp = cat.dataset_fingerprint
            assert fp

    def test_live_only_month_catalog_and_store_newest_month(self, tmp_path, monkeypatch):
        from datetime import datetime

        import pandas as pd
        from tradex_interfaces.lake import store

        from duck_analytics.catalog import DuckDBCatalog
        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        cold_root = tmp_path / "ohlcv"
        cold_root.mkdir(parents=True)
        live_dir = tmp_path / "ohlcv_live" / "date=2026-09-01"
        live_dir.mkdir(parents=True)
        pd.DataFrame(
            [
                {
                    "symbol": "NEWCO",
                    "exchange": "NSE",
                    "kind": "equity",
                    "timeframe": "1m",
                    "timestamp": pd.Timestamp("2026-09-01 09:20:00"),
                    "open": 100.0,
                    "high": 102.0,
                    "low": 99.0,
                    "close": 101.5,
                    "volume": 500,
                }
            ]
        ).to_parquet(live_dir / "minute=0920.parquet", index=False)

        cfg = AnalyticsConfig(base_path=cold_root, months=((2026, 9),))
        with DuckDBCatalog(cfg) as cat:
            schema = dict(cat.schema_of("ohlcv_raw"))
            assert schema["symbol"] == "VARCHAR"
            assert schema["year"] == "BIGINT"
            assert schema["month"] == "BIGINT"
            assert schema["ts"] == "TIMESTAMP"
            res = QueryService(cat, cfg).execute(
                "SELECT symbol, year, month, close FROM ohlcv ORDER BY ts"
            )
            assert res.rows == [("NEWCO", 2026, 9, 101.5)]

        monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
        monkeypatch.setattr(store, "now", lambda _tz=None: datetime(2026, 9, 1, 9, 25))
        assert store.newest_month() == (2026, 9)
        recent_files, _count = store.recent_parquet_files(months_back=1)
        assert any("minute=0920.parquet" in f for f in recent_files)
        cat, svc = store.service_for_files(recent_files)
        try:
            res = svc.execute("SELECT symbol, year, month, close FROM ohlcv")
            assert res.rows == [("NEWCO", 2026, 9, 101.5)]
        finally:
            cat.close()

    def test_query_service_refreshes_views_before_retry_on_io_exception(self):
        import threading

        import duckdb

        from duck_analytics.config import AnalyticsConfig
        from duck_analytics.query import QueryService

        class _FakeRel:
            description = [("ok",)]

            def fetchall(self):
                return [(1,)]

        class _FakeCon:
            def __init__(self):
                self.calls = 0

            def execute(self, _sql, _args):
                self.calls += 1
                if self.calls == 1:
                    raise duckdb.IOException(
                        "No files found that match the pattern 'ohlcv_live/date=*/minute=*.parquet'"
                    )
                return _FakeRel()

            def interrupt(self):
                pass

        class _FakeCatalog:
            def __init__(self):
                self.connection = _FakeCon()
                self.execution_lock = threading.RLock()
                self.dataset_fingerprint = "fp"
                self.events: list[str] = []
                orig_execute = self.connection.execute

                def _recording_execute(sql, args):
                    self.events.append("execute")
                    return orig_execute(sql, args)

                self.connection.execute = _recording_execute

            def refresh_views(self):
                self.events.append("refresh_views")

        cat = _FakeCatalog()
        svc = QueryService(cat, AnalyticsConfig(statement_timeout_s=0))
        res = svc.execute("SELECT 1 AS ok")
        assert res.rows == [(1,)]
        assert cat.events == ["execute", "refresh_views", "execute"]
