"""Public tables: "Play" seats people at once, bots fill the empty seats, and
people take over bots' seats (cards and all) as they come."""
import random

import pytest

from server import rooms as R
from server.engine import BETTING, OVER, REVEAL
from server.rooms import Lobby, LobbyError


@pytest.fixture
def lobby():
    return Lobby(rng=random.Random(7))


def join(lobby, name, now=0.0, avatar=None):
    p = lobby.hello(None, name, now, avatar=avatar)
    lobby.set_connected(p.id, True, now)
    return p.id


def run_until(lobby, room, done, now, step=0.5, limit=20_000):
    """Tick the clock (people press "Next deal" at once) until ``done()``."""
    for _ in range(limit):
        if done():
            return now
        now += step
        lobby.tick(now)
        game = room.game
        if game and game.phase == REVEAL:
            for seat in game.alive():
                if seat.id not in room.bot_ids and seat.id not in game.ready:
                    lobby.act(seat.id, {"type": "ready"}, now)
    raise AssertionError("never happened")


def test_play_starts_a_table_with_bots_at_once(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    assert room.public and room.status == "playing"
    assert len(room.game.seats) == R.PUBLIC_TABLE_SIZE
    assert [s.id for s in room.game.seats].count(a) == 1
    assert len(room.bot_ids) == R.PUBLIC_TABLE_SIZE - 1
    snap = lobby.snapshot(room, a, 0)
    assert snap["room"]["public"] and not snap["me"]["is_host"]
    assert lobby.room_list() == []  # public tables are never listed


def test_play_again_keeps_your_table(lobby):
    a = join(lobby, "Ada")
    assert lobby.play(a, 0) is lobby.play(a, 1)


def test_nobody_hosts_a_public_table(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    bot = next(iter(room.bot_ids))
    for call in (lambda: lobby.add_bot(a, 1), lambda: lobby.kick(a, bot, 1),
                 lambda: lobby.start_game(a, 1), lambda: lobby.shuffle_seats(a, 1)):
        with pytest.raises(LobbyError, match="not_host|game_in_progress"):
            call()


def test_second_player_joins_the_same_table_and_takes_a_bot_seat(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    b = join(lobby, "Bob")
    assert lobby.play(b, 1) is room
    assert room.members[b].role == "spectator"  # watches until the next deal
    deal = room.game.deal_no
    now = run_until(lobby, room, lambda: room.game.deal_no > deal or room.game.phase == OVER, 1.0)
    if room.game.phase != OVER:
        seat = room.game.seat(b)
        assert seat is not None and not seat.out
        assert room.members[b].role == "player"
        assert len(room.game.seats) == R.PUBLIC_TABLE_SIZE  # took a bot's place, didn't add one
        assert len(seat.hand) == seat.cards
        assert any(e["type"] == "seat_taken" and e["player_id"] == b for e in room.log)
    assert lobby.problems == []


def test_takeover_picks_the_bot_with_fewest_cards(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    bots = [s for s in room.game.seats if s.id in room.bot_ids]
    bots[0].cards, bots[1].cards, bots[2].cards = 3, 2, 3
    target = bots[1]
    b = join(lobby, "Bob")
    lobby.play(b, 1)
    lobby._take_bot_seats(room, 1)
    assert target.id == b and target.cards == 2


def test_tables_fill_up_before_a_new_one_opens(lobby):
    ids = [join(lobby, f"P{i}") for i in range(R.PUBLIC_TABLE_SIZE + 1)]
    tables = [lobby.play(pid, i) for i, pid in enumerate(ids)]
    assert len({t.id for t in tables[:R.PUBLIC_TABLE_SIZE]}) == 1
    assert tables[-1] is not tables[0]  # the fifth person gets a new table


def test_leaving_mid_game_hands_the_seat_to_a_bot(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    b = join(lobby, "Bob")
    lobby.play(b, 1)
    lobby._take_bot_seats(room, 1)
    seat = room.game.seat(b)
    cards, deal = seat.cards, room.game.deal_no
    lobby.leave(b, 2)
    assert seat.id in room.bot_ids and not seat.out and seat.cards == cards
    assert room.game.deal_no == deal  # no redeal: the bot plays on with the same hand
    assert b not in room.members and lobby.problems == []


def test_last_person_leaving_closes_the_table(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    lobby.leave(a, 1)
    assert room.id not in lobby.rooms


def test_away_too_long_a_bot_plays_on(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    b = join(lobby, "Bob")
    lobby.play(b, 1)
    lobby._take_bot_seats(room, 1)
    lobby.set_connected(b, False, 2)
    lobby.tick(2 + R.FORFEIT_AFTER)
    assert room.game.seat(b) is None and room.members[b].role == "spectator"
    assert len(room.game.alive()) + sum(1 for s in room.game.seats if s.out) == R.PUBLIC_TABLE_SIZE


def test_next_game_starts_by_itself_and_reseats(lobby):
    a = join(lobby, "Ada")
    room = lobby.play(a, 0)
    now = run_until(lobby, room, lambda: room.game.phase == OVER, 0.0)
    lobby.tick(now + 0.1)
    snap = lobby.snapshot(room, a, now + 0.1)
    assert snap["room"]["next_game_at"] is not None
    b = join(lobby, "Bob", now + 1)
    assert lobby.play(b, now + 1) is room
    assert room.members[b].role == "player"  # between games: seated straight away
    run_until(lobby, room, lambda: room.status == "playing", now + 1)
    seated = [s.id for s in room.game.seats]
    assert a in seated and b in seated and len(seated) == R.PUBLIC_TABLE_SIZE
    assert lobby.problems == []


def test_no_restart_while_nobody_is_there(lobby):
    a = join(lobby, "Ada")
    b = join(lobby, "Bob")
    room = lobby.play(a, 0)
    now = run_until(lobby, room, lambda: room.game.phase == OVER, 0.0)
    lobby.set_connected(a, False, now)
    lobby.tick(now + 0.1)
    lobby.tick(now + 100)
    assert room.status == "finished"
    lobby.play(b, now + 101)  # someone arrives: the next game starts right away
    lobby.tick(now + 101.5)
    assert room.status == "playing" and room.game.seat(b) is not None


def test_avatars_show_and_bots_get_the_robot(lobby):
    a = join(lobby, "Ada", avatar="🦊")
    room = lobby.play(a, 0)
    snap = lobby.snapshot(room, a, 0)
    by_id = {p["id"]: p for p in snap["players"]}
    assert by_id[a]["avatar"] == "🦊"
    assert all(by_id[b]["avatar"] == "🤖" for b in room.bot_ids)
    lobby.set_avatar(a, "🐼", 1)
    assert {p["id"]: p for p in lobby.snapshot(room, a, 1)["players"]}[a]["avatar"] == "🐼"


@pytest.mark.parametrize("bad", ["🤖", "abc", "", None, 5, "x" * 40, "🦊a"])
def test_odd_avatars_are_refused(lobby, bad):
    a = join(lobby, "Ada", avatar=bad)
    assert lobby.profiles[a].avatar is None
    with pytest.raises(LobbyError, match="bad_avatar"):
        lobby.set_avatar(a, bad, 0)


def test_public_table_survives_a_restart(lobby):
    a = join(lobby, "Ada", avatar="🦊")
    room = lobby.play(a, 0)
    saved = lobby.room_to_dict(room, 5)
    again = Lobby(rng=random.Random(1))
    again.restore([lobby.profile_to_dict(lobby.profiles[a])], [saved], 10)
    restored = again.rooms[room.id]
    assert restored.public and again.profiles[a].avatar == "🦊"


def test_many_public_games_with_people_coming_and_going():
    """Soak test: people join and leave public tables while bots play on."""
    for seed in range(4):
        lobby = Lobby(rng=random.Random(seed))
        rng = random.Random(seed)
        people, now = [], 0.0
        for step in range(4000):
            now += 0.5
            if rng.random() < 0.01:
                pid = join(lobby, f"P{step}", now)
                lobby.play(pid, now)
                people.append(pid)
            if people and rng.random() < 0.004:
                lobby.leave(people.pop(rng.randrange(len(people))), now)
            lobby.tick(now)
            for room in list(lobby.rooms.values()):
                game = room.game
                if game and game.phase == REVEAL:
                    for seat in game.alive():
                        if seat.id not in room.bot_ids and seat.id not in game.ready:
                            lobby.act(seat.id, {"type": "ready"}, now)
                assert len(room.humans()) <= R.PUBLIC_TABLE_SIZE + 1
        assert lobby.problems == [], lobby.problems[:1]
