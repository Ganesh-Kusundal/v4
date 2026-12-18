from tradex_domain.universe import universe_industries


def test_industries_come_from_the_csv(tmp_path):
    (tmp_path / "nifty500_list.csv").write_text(
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Example Bank,Financial Services,EXAMPLEBANK,EQ,INE000A01001\n"
        "No Industry,,BLANK,EQ,INE000A01002\n"
        "A Bond,Financial Services,BOND1,N1,INE000A01003\n", encoding="utf-8")
    assert universe_industries("nifty500", tmp_path) == {"EXAMPLEBANK": "Financial Services"}
