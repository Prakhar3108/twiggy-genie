"""The demo checks its own claims, so running it here keeps it true."""
from demo import lunch


def test_every_claim_in_the_demo_holds(base_url):
    scenes = []
    lunch(base_url, scenes.append)
    assert len(scenes) == 7
