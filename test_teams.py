import itertools
import random
import unittest

from model import qualified_teams


class TeamTests(unittest.TestCase):
    def test_against_product(self):
        rng = random.Random(73)
        for _ in range(200):
            crew = {i: dict(skills=rng.sample("ABC", rng.randrange(4)))
                    for i in range(rng.randrange(7))}
            free = {i: rng.randrange(3) for i in crew}
            roles = rng.choices("ABC", k=rng.randrange(5))
            pools = [[i for i in crew if free[i] and skill in crew[i]["skills"]]
                     for skill in roles]
            expected = sorted({tuple(sorted(t)) for t in itertools.product(*pools)
                               if len(set(t)) == len(t)})
            self.assertEqual(qualified_teams(crew, roles, free), expected)

    def test_repeated_roles(self):
        crew = {i: dict(skills="AB") for i in range(12)}
        free = dict.fromkeys(crew, 1)
        for skills in ("AAAAAAAA", "AAAABBBB"):
            self.assertEqual(len(qualified_teams(crew, skills, free)), 495)
