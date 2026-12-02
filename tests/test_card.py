from sentry.association import Box, Person
from sentry.card import CardTrigger, card_shaped, crop_region, without_card_faces


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_card_shape_in_either_orientation():
    assert card_shaped(86, 54)
    assert card_shaped(54, 86)
    assert not card_shaped(100, 100)  # square
    assert not card_shaped(300, 50)  # a strip
    assert not card_shaped(0, 50)


CARD = Box(200, 100, 360, 200)


def test_trigger_fires_once_the_card_is_held_still():
    clock = FakeClock()
    trigger = CardTrigger(hold=0.5, clock=clock)
    assert trigger.update([CARD]) is None
    clock.t = 0.3
    assert trigger.update([Box(203, 102, 362, 201)]) is None  # small jitter: still holding
    clock.t = 0.6
    assert trigger.update([CARD]) == CARD


def test_trigger_restarts_the_hold_when_the_card_moves():
    clock = FakeClock()
    trigger = CardTrigger(hold=0.5, clock=clock)
    trigger.update([CARD])
    clock.t = 0.4
    assert trigger.update([Box(300, 100, 460, 200)]) is None  # moved a lot: new hold
    clock.t = 0.7
    assert trigger.update([Box(300, 100, 460, 200)]) is None  # only 0.3 s still
    clock.t = 0.95
    assert trigger.update([Box(300, 100, 460, 200)]) is not None


def test_trigger_needs_the_card_in_view_the_whole_time():
    clock = FakeClock()
    trigger = CardTrigger(hold=0.5, clock=clock)
    trigger.update([CARD])
    clock.t = 0.3
    trigger.update([])  # lost for a frame
    clock.t = 0.6
    assert trigger.update([CARD]) is None


def test_trigger_waits_between_shots():
    clock = FakeClock()
    trigger = CardTrigger(hold=0.5, cooldown=2.0, clock=clock)
    trigger.update([CARD])
    clock.t = 0.5
    assert trigger.update([CARD]) is not None
    clock.t = 1.0
    trigger.update([CARD])
    clock.t = 1.6
    assert trigger.update([CARD]) is None  # held, but still in the cooldown
    clock.t = 2.6
    assert trigger.update([CARD]) is not None


def test_crop_scales_the_card_to_the_still_with_a_margin():
    # 480x640 stream (portrait, after rotation) and a 1200x1600 still.
    crop = crop_region(Box(100, 200, 300, 330), (480, 640), (1200, 1600), margin=0.1)
    assert (crop.x1, crop.y1, crop.x2, crop.y2) == (200, 467, 800, 858)


def test_crop_stays_inside_the_still():
    crop = crop_region(Box(0, 0, 480, 640), (480, 640), (1200, 1600), margin=0.5)
    assert (crop.x1, crop.y1, crop.x2, crop.y2) == (0, 0, 1200, 1600)


def test_text_found_in_the_crop_maps_back_to_the_stream():
    crop = crop_region(Box(100, 200, 300, 330), (480, 640), (1200, 1600), margin=0.0)
    # Text at the crop's top-left corner, 100x25 still pixels.
    box = crop.to_frame(Box(0, 0, 100, 25))
    assert (box.x1, box.y1, box.x2, box.y2) == (100, 200, 140, 210)


def test_the_photo_on_a_card_is_not_a_person():
    holder = Person(1, Box(0, 0, 300, 600))
    card_face = Person(2, Box(320, 110, 360, 160))
    card = Box(200, 100, 380, 210)
    assert without_card_faces([holder, card_face], [card]) == [holder]


def test_people_are_kept_without_cards():
    people = [Person(1, Box(0, 0, 300, 600))]
    assert without_card_faces(people, []) == people


def test_a_card_filling_most_of_the_frame_is_too_close():
    from sentry.card import too_close

    assert not too_close(Box(100, 100, 290, 220), 480)  # 40 % of the width: readable
    assert too_close(Box(60, 100, 420, 330), 480)  # 75 %: out of focus
