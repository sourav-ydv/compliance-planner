from scripts.quote_repair_demo import main


def test_demo_runs_and_leaves_no_bad_citation(capsys):
    main()
    out = capsys.readouterr().out
    assert "citations in the answer that fail check_quote: 0" in out
    assert "invented                       rejected   rejected" in out
