"""On Matches an accepted card opens its chat from the Chat button, keeps Withdraw one tap
under More, and the sheet for new matches closes without script."""

import pytest

from app.db import matches
from e2e.helpers import accepted_match, sign_in_page

pytestmark = pytest.mark.e2e


def test_tapping_an_accepted_cards_chat_button_opens_its_chat(phone):
    p = sign_in_page(phone, "(310) 555-0180")
    match_id = accepted_match(p.id)
    phone.goto("/matches")
    phone.get_by_role("button", name="Close").click()  # the match sheet
    chat = phone.get_by_role("link", name="Chat")
    # the card leads with Chat: it is the first link, above More and what is folded in it
    card = chat.locator("xpath=ancestor::div[contains(@class, 'rounded-3xl')][1]")
    assert (
        chat.bounding_box()["y"]
        < card.get_by_text("More …", exact=True).bounding_box()["y"]
    )
    chat.click()
    phone.wait_for_url(f"**/chat/{match_id}")


def test_the_card_shows_add_to_calendar_and_an_outlined_more_button(phone):
    p = sign_in_page(phone, "(310) 555-0183")
    accepted_match(p.id)
    phone.goto("/matches")
    phone.get_by_role("button", name="Close").click()
    # visible with nothing opened
    assert phone.get_by_role("link", name="Apple").is_visible()
    more = phone.get_by_text("More …", exact=True)
    assert more.bounding_box()["height"] >= 44
    assert more.evaluate("e => getComputedStyle(e).borderTopWidth") != "0px"
    assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_card_leaves_withdraw_clickable_under_more(phone):
    p = sign_in_page(phone, "(310) 555-0181")
    match_id = accepted_match(p.id)
    phone.goto("/matches")
    phone.get_by_role("button", name="Close").click()
    assert phone.locator("dialog").evaluate("d => !d.open")
    phone.get_by_text("More …", exact=True).click()
    phone.get_by_role("link", name="Withdraw").click()
    phone.wait_for_url(f"**/matches/{match_id}/withdraw")
    phone.get_by_role("button", name="Withdraw").click()
    phone.wait_for_url("**/matches")
    assert matches[match_id].status == "withdrawn"


def test_the_match_sheet_is_modal_and_escape_closes_it(phone):
    p = sign_in_page(phone, "(310) 555-0182")
    accepted_match(p.id)
    phone.goto("/deck")
    sheet = phone.locator("dialog.cm-moment")
    assert sheet.evaluate("d => d.matches(':modal')")
    phone.keyboard.press("Escape")
    assert sheet.evaluate("d => !d.open")
