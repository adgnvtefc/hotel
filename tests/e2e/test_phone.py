"""hotel.phone against small pages in the Chrome already on this machine."""

import pytest
from playwright.sync_api import sync_playwright

from hotel.phone import SIZES, fit_problems, input_problems, viewport_problems

VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1">'
SCREEN = "<style>html,body{margin:0;height:100%;overflow:hidden}.screen{height:100%;overflow-y:auto}</style>"


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        yield browser.new_page()
        browser.close()


def show(page, body, head=VIEWPORT, size=SIZES[0]):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.set_content(f"<!DOCTYPE html><html><head>{head}{SCREEN}</head><body>{body}</body></html>")


@pytest.mark.parametrize("size", SIZES)
def test_a_screen_that_fits_has_no_problems(page, size):
    show(page, '<div class="screen"><h1>Title</h1><button>Start</button></div>', size=size)
    assert fit_problems(page) == []
    assert viewport_problems(page) == []
    assert input_problems(page) == []


def test_a_screen_part_that_overflows_is_reported_unless_it_may_scroll(page):
    show(page, '<div class="screen"><div style="height:2000px"></div><button>Start</button></div>')
    problems = fit_problems(page)
    assert any("div.screen scrolls" in p for p in problems)
    assert fit_problems(page, may_scroll=".screen") == []


def test_the_page_itself_scrolling_is_reported(page):
    page.set_viewport_size({"width": 375, "height": 667})
    page.set_content(f"<!DOCTYPE html><html><head>{VIEWPORT}</head><body><div style='height:2000px'></div></body></html>")
    assert any(p.startswith("the page scrolls") for p in fit_problems(page))


def test_a_button_off_the_side_is_cut_off(page):
    show(page, '<div class="screen"><button style="position:absolute;left:340px;width:100px">Wide</button></div>')
    assert any("button is cut off" in p for p in fit_problems(page))


def test_pinch_zoom_turned_off_is_reported(page):
    show(page, "", head='<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">')
    assert viewport_problems(page) == ["pinch-to-zoom is off: the viewport tag sets maximum-scale=1"]
    show(page, "", head='<meta name="viewport" content="width=device-width, user-scalable=no">')
    assert viewport_problems(page) == ["pinch-to-zoom is off: the viewport tag sets user-scalable=no"]


def test_small_text_in_a_text_box_is_reported(page):
    show(page, '<input id="name" style="font-size:14px"><input style="font-size:16px">')
    assert input_problems(page) == ["input#name has 14px text; iPhone zooms in on text boxes under 16px"]
