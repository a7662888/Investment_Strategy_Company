from desktop_market_watch import event


def test_desktop_price_observation():
    assert event(89,(90,110)) == "跌破前20日低點"
    assert event(111,(90,110)) == "突破前20日高點"
    for p in (0,90,100,110):
        assert event(p,(90,110)) is None
    assert event(90,None) is None
