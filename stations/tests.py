from stations.normalize import normalize_place, parse_state, strip_gazetteer_suffix


def test_normalize_place_variants_match():
    assert normalize_place("St. Louis") == normalize_place("SAINT LOUIS") == "SAINT LOUIS"
    assert normalize_place("Ft Worth") == normalize_place("Fort Worth")
    assert normalize_place("Mt. Vernon") == "MOUNT VERNON"
    assert normalize_place("Winston-Salem") == "WINSTON SALEM"
    assert normalize_place("Cañon City") == normalize_place("Canon City")
    assert normalize_place("Mc Dermitt") == normalize_place("McDermitt")


def test_strip_gazetteer_suffix():
    assert strip_gazetteer_suffix("Big Cabin town") == "Big Cabin"
    assert strip_gazetteer_suffix("Indianapolis city (balance)") == "Indianapolis"
    assert strip_gazetteer_suffix("Anchorage municipality") == "Anchorage"
    assert strip_gazetteer_suffix("Paradise CDP") == "Paradise"
    # "City"/"Town" that are part of the real name must survive.
    assert strip_gazetteer_suffix("Oklahoma City city") == "Oklahoma City"
    assert strip_gazetteer_suffix("Carson City city") == "Carson City"
    assert strip_gazetteer_suffix("Boulder Town town") == "Boulder Town"
    assert strip_gazetteer_suffix(
        "Nashville-Davidson metropolitan government (balance)"
    ) == "Nashville-Davidson"


def test_parse_state():
    assert parse_state("tx") == "TX"
    assert parse_state("Texas") == "TX"
    assert parse_state("ON") is None  # Ontario is not a US state
