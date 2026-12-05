"""Query guard tests — read-only enforcement, caps, truncation."""

from __future__ import annotations

import pytest

from duck_analytics.query import QueryNotAllowedError


class TestGuards:
    @pytest.mark.parametrize("sql", [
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
    ])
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
        res = service.execute(
            "WITH c AS (SELECT 1 AS x) SELECT sum(x) FROM c"
        )
        assert res.rows[0][0] == 1


class TestCaps:
    def test_server_limit_appended(self, service):
        # 6 fixture days x 30 bars for TCS; ask as if unlimited — cap at 10.
        res = service.execute(
            "SELECT ts FROM ohlcv WHERE symbol='TCS'", limit=10
        )
        assert res.row_count == 10
        assert res.truncated is True
        assert res.total_row_count == 180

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

        cfg = AnalyticsConfig(base_path=tmp_path / "missing",
                              statement_timeout_s=0.2)
        svc = QueryService(catalog, cfg)
        with pytest.raises(Exception) as ei:
            svc.execute(
                "WITH RECURSIVE t(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM t) "
                "SELECT sum(x) FROM t"  # infinite recursion → interrupted
            )
        assert "interrupt" in str(ei.value).lower() or "timed out" in str(ei.value).lower() \
            or "INTERRUPTED" in str(ei.value)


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

    @pytest.mark.parametrize("sql", [
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM read_parquet('/etc/shadow')",
        "SELECT * FROM read_json('/etc/passwd')",
        "SELECT * FROM sniff_csv('/etc/passwd')",
        "SELECT * FROM glob('/etc/*')",
    ])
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

    @pytest.mark.parametrize("sql", [
        "SELECT * FROM (SELECT * FROM information_schema.tables) t",
        "SELECT count(*) FROM ohlcv JOIN (SELECT * FROM pg_tables) p ON true",
        "WITH c AS (SELECT * FROM pg_tables) SELECT count(*) FROM c",
        "SELECT * FROM (SELECT * FROM (SELECT * FROM pg_tables) t) u",
        "SELECT count(*) FROM ohlcv WHERE EXISTS (SELECT 1 FROM pg_tables)",
    ])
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
            "SELECT count(*) FROM ohlcv o JOIN (SELECT DISTINCT symbol FROM ohlcv) s "
            "USING (symbol)"
        )
        assert res.rows[0][0] > 0


class TestGuardBypassesRound1:
    """Reviewer-executed bypasses: comma joins, comment gluing, TABLE terms."""

    def test_spaced_comma_join_foreign_table_rejected(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(
                "SELECT count(*) FROM ohlcv , information_schema.tables"
            )

    def test_spaced_comma_join_quoted_path_rejected(self, service, lake):
        path = next(lake.rglob("data.parquet"))
        with pytest.raises(QueryNotAllowedError, match="quoted-string"):
            service.execute(f"SELECT count(*) FROM ohlcv , '{path}'")

    @pytest.mark.parametrize("sql", [
        "SELECT * FROM/**/pg_tables",
        "SELECT count(*) FROM ohlcv JOIN/**/pg_tables ON true",
    ])
    def test_comment_glued_from_join_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    @pytest.mark.parametrize("sql", [
        "SELECT count(*) FROM ( /*x*/ SELECT * FROM information_schema.tables) t",
        "( /*x*/ SELECT * FROM information_schema.tables)",
    ])
    def test_comment_first_paren_foreign_table_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    @pytest.mark.parametrize("sql", [
        "SELECT * FROM pg_tables /* WITH pg_tables AS (SELECT 1 AS x) */",
        "SELECT * FROM pg_tables /* , pg_tables AS (SELECT 1 AS x) */",
    ])
    def test_fake_cte_in_comment_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    @pytest.mark.parametrize("sql", [
        "SELECT count(*) FROM (TABLE information_schema.tables) t",
        "SELECT count(*) FROM ohlcv WHERE EXISTS (TABLE information_schema.tables)",
    ])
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
            service.execute(
                "SELECT count(*) FROM ohlcv -- don't\n, pg_tables WHERE symbol='TCS'"
            )

    def test_apostrophe_in_line_comment_legit_query_allowed(self, service):
        res = service.execute(
            "SELECT count(*) AS n FROM ohlcv -- don't drop anything\n"
            "WHERE symbol='TCS'"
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
            service.execute(
                'SELECT count(*) FROM ohlcv AS "x--y" , information_schema.tables'
            )

    def test_block_comment_marker_inside_quoted_alias_does_not_hide_join(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(
                'SELECT count(*) FROM ohlcv AS "x/*y" , information_schema.tables /*z*/'
            )

    def test_line_comment_marker_inside_quoted_alias_does_not_hide_quoted_path(
        self, service, lake
    ):
        path = next(lake.rglob("data.parquet"))
        with pytest.raises(QueryNotAllowedError, match="quoted-string"):
            service.execute(
                f"SELECT count(*) FROM ohlcv AS \"x--y\" , '{path}'"
            )

    def test_fake_cte_inside_quoted_alias_info_schema_rejected(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(
                'SELECT * FROM information_schema.tables AS "a, tables AS (b"'
            )

    def test_fake_cte_inside_quoted_alias_pg_tables_rejected(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(
                'SELECT * FROM pg_tables AS "a, pg_tables AS (b"'
            )

    def test_apostrophe_inside_quoted_alias_does_not_hide_join(self, service):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(
                "SELECT count(*) FROM ohlcv AS \"don't\" , "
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
        with pytest.raises(QueryNotAllowedError, match="quoted-string"):
            service.execute(f"SELECT count(*) FROM ohlcv , $${path}$$")

    @pytest.mark.parametrize("sql", [
        'SELECT * FROM "information_schema"."tables"',
        'SELECT * FROM "pg_tables"',
    ])
    def test_quoted_foreign_table_rejected(self, service, sql):
        with pytest.raises(QueryNotAllowedError, match="allowlist"):
            service.execute(sql)

    def test_legit_quoted_alias_allowed(self, service):
        res = service.execute(
            "SELECT count(*) AS n FROM ohlcv AS \"my alias\" WHERE symbol='TCS'"
        )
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
        res = service.execute(
            'WITH "c" AS (SELECT * FROM ohlcv) SELECT count(*) FROM "c"'
        )
        assert res.rows[0][0] > 0

    def test_dollar_quoted_literal_allowed(self, service):
        res = service.execute(
            "SELECT count(*) AS n FROM ohlcv WHERE symbol = $$TCS$$"
        )
        assert res.rows[0][0] > 0

    def test_e_string_literal_allowed(self, service):
        res = service.execute(r"SELECT E'x\'y' AS s FROM ohlcv LIMIT 1")
        assert res.rows[0][0] == "x'y"


class TestPatternsDateInjection:
    def test_quote_bearing_end_rejected(self, service):
        from duck_analytics.patterns import load_daily_closes

        with pytest.raises(ValueError):
            load_daily_closes(
                service, end="2026-08-05' OR '1'='1", min_history=1
            )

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
