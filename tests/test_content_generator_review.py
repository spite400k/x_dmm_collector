import importlib
import json
import logging
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def load_content_generator_review_module():
    module_name = "utils.content_generator_review"
    if "openai" not in sys.modules:
        openai_mock = MagicMock()
        openai_mock.OpenAI = MagicMock()
        sys.modules["openai"] = openai_mock
    try:
        import selenium.webdriver  # noqa: F401
    except ImportError:
        selenium_mock = ModuleType("selenium")
        selenium_mock.webdriver = ModuleType("selenium.webdriver")
        selenium_mock.webdriver.Chrome = MagicMock()
        selenium_mock.webdriver.common = ModuleType("selenium.webdriver.common")
        selenium_mock.webdriver.common.by = ModuleType("selenium.webdriver.common.by")
        selenium_mock.webdriver.common.by.By = MagicMock()
        selenium_mock.webdriver.chrome = ModuleType("selenium.webdriver.chrome")
        selenium_mock.webdriver.chrome.options = ModuleType("selenium.webdriver.chrome.options")
        selenium_mock.webdriver.chrome.options.Options = MagicMock()
        selenium_mock.webdriver.chrome.service = ModuleType("selenium.webdriver.chrome.service")
        selenium_mock.webdriver.chrome.service.Service = MagicMock()
        selenium_mock.webdriver.support = ModuleType("selenium.webdriver.support")
        selenium_mock.webdriver.support.ui = ModuleType("selenium.webdriver.support.ui")
        selenium_mock.webdriver.support.ui.WebDriverWait = MagicMock()
        selenium_mock.webdriver.support.expected_conditions = MagicMock()
        selenium_mock.common = ModuleType("selenium.common")
        selenium_mock.common.exceptions = ModuleType("selenium.common.exceptions")
        selenium_mock.common.exceptions.InvalidSessionIdException = Exception
        selenium_mock.common.exceptions.WebDriverException = Exception
        sys.modules["selenium"] = selenium_mock
        sys.modules["selenium.webdriver"] = selenium_mock.webdriver
        sys.modules["selenium.webdriver.common"] = selenium_mock.webdriver.common
        sys.modules["selenium.webdriver.common.by"] = selenium_mock.webdriver.common.by
        sys.modules["selenium.webdriver.chrome"] = selenium_mock.webdriver.chrome
        sys.modules["selenium.webdriver.chrome.options"] = selenium_mock.webdriver.chrome.options
        sys.modules["selenium.webdriver.chrome.service"] = selenium_mock.webdriver.chrome.service
        sys.modules["selenium.webdriver.support"] = selenium_mock.webdriver.support
        sys.modules["selenium.webdriver.support.ui"] = selenium_mock.webdriver.support.ui
        sys.modules["selenium.common"] = selenium_mock.common
        sys.modules["selenium.common.exceptions"] = selenium_mock.common.exceptions
    if module_name in sys.modules:
        return importlib.reload(sys.modules[module_name])
    return importlib.import_module(module_name)


@pytest.fixture
def review_module():
    return load_content_generator_review_module()


def test_generate_review_insights_uses_structured_prompt(review_module, caplog):
    ai_payload = {
        "review_digest": "要約",
        "portal_copy_beaf": "BEAFコピー",
        "portal_copy_aidma": "AIDMAコピー",
        "content_score": 80,
        "emotion_score": 75,
        "attraction_score": 70,
        "genre_axis1_score": 85,
        "genre_axis2_score": 65,
        "reader_types": ["タイA", "タイB"],
        "warning_points": ["注意A"],
    }
    message = MagicMock()
    message.content = json.dumps(ai_payload)
    choice = MagicMock()
    choice.message = message
    response = MagicMock()
    response.choices = [choice]
    response.model = "gpt-5.6-luna"
    response.usage = SimpleNamespace(
        prompt_tokens=1200,
        completion_tokens=800,
        total_tokens=2000,
        prompt_tokens_details=SimpleNamespace(cached_tokens=100),
    )

    reviews = [{"rating": 5, "text": "とても良い作品でした"}]

    caplog.set_level(logging.INFO)
    with patch.object(review_module.client.chat.completions, "create", return_value=response) as create_mock:
        result = review_module.generate_review_insights(
            reviews=reviews,
            html_summary="あらすじテキスト",
            review_avg=4.5,
            review_count=10,
            genre_type="doujin_digital_doujin",
            product_context={
                "title": "テスト作品",
                "genres": "OL",
                "price": "¥1000",
                "ranking_label": "該当なし",
            },
            content_id="cid-1",
        )

        call_kwargs = create_mock.call_args.kwargs
        assert call_kwargs["response_format"] == {"type": "json_object"}
        messages = call_kwargs["messages"]
        assert messages[0]["content"] == review_module.build_review_insights_system_prompt(
            "aidma"
        )
        system_content = messages[0]["content"]
        assert "件数が少ないため" in system_content
        assert "AIDMA" in system_content
        assert "厳しめ" not in system_content
        assert "75点" not in system_content
        assert "1〜3件" not in system_content
        assert "なければ空配列" in system_content
        assert "portal_copy_beaf" not in system_content
        assert "レビュー件数が少ない場合は過信しない" not in system_content
        assert "執筆原則（意見 × ユーザーファースト）" in system_content
        assert "誰に」「何が」「どう刺さるか" in system_content
        assert "読者が知れて嬉しい具体情報か" in system_content
        assert "自我アピールは禁止" in system_content
        user_content = messages[1]["content"]
        assert "あらすじテキスト" in user_content
        assert "とても良い作品でした" in user_content
        assert "刺さり度（フェチ）" in user_content
        assert "タイプ1" not in user_content
        assert "ワーニング1" not in user_content
        assert '"reader_types": ["...", "..."]' in user_content
        assert "portal_copy_aidma" in user_content
        assert "AIDMA法" in user_content
        assert "なければ空配列" in user_content
        assert '"warning_points": []' in user_content
        assert "portal_copy_beaf" not in user_content
        assert "review_digest" in result
        assert result["portal_copy_aidma"] == "AIDMAコピー"
        assert "portal_copy_beaf" not in result
        assert "total_score" in result
        assert (
            "OpenAI usage purpose=review_insights content_id=cid-1 "
            "model=gpt-5.6-luna prompt_tokens=1200 completion_tokens=800 "
            "total_tokens=2000 cached_tokens=100"
        ) in caplog.text


def test_handle_safe_mode_skips_when_not_age_check(review_module):
    driver = MagicMock()
    driver.current_url = "https://video.dmm.co.jp/amateur/content/?id=x"
    driver.title = "作品"
    driver.find_elements.return_value = []
    assert review_module.handle_safe_mode(driver) is True
    driver.execute_script.assert_not_called()


def test_handle_safe_mode_clicks_modal_yes(review_module):
    driver = MagicMock()
    driver.current_url = "https://www.dmm.co.jp/age_check/=/?rurl=https://video.dmm.co.jp/"
    driver.title = "年齢認証 - FANZA"
    btn = MagicMock()
    wait = MagicMock()
    wait.until.side_effect = [btn, True]
    with patch.object(review_module, "WebDriverWait", return_value=wait):
        assert review_module.handle_safe_mode(driver) is True
    driver.execute_script.assert_called_once()
    driver.add_cookie.assert_called()
    cookie = driver.add_cookie.call_args.args[0]
    assert cookie["name"] == "age_check_done"
    assert cookie["value"] == "1"


def test_apply_age_check_cookie_swallows_error(review_module):
    driver = MagicMock()
    driver.add_cookie.side_effect = Exception("not on domain")
    review_module.apply_age_check_cookie(driver)


def test_handle_safe_mode_ignores_helpful_yes_on_product_page(review_module):
    """同人・comic の「参考になりましたか？ はい」を年齢確認と誤認しない。"""
    driver = MagicMock()
    driver.current_url = "https://www.dmm.co.jp/dc/doujin/-/detail/=/cid=d_798570/"
    driver.title = "同人作品"

    def find_elements(by, sel):
        if sel == "はい" or (isinstance(sel, str) and "はい" in sel):
            return [MagicMock()]
        return []

    driver.find_elements.side_effect = find_elements
    assert review_module.handle_safe_mode(driver) is True
    driver.execute_script.assert_not_called()
    driver = MagicMock()
    driver.current_url = "https://www.dmm.co.jp/age_check/=/?rurl=x"
    driver.title = "年齢認証"
    wait = MagicMock()
    wait.until.side_effect = Exception("not clickable")
    with patch.object(review_module, "WebDriverWait", return_value=wait):
        assert review_module.handle_safe_mode(driver) is False
    driver.execute_script.assert_not_called()


def test_scrape_review_comments_skips_when_age_gate_stuck(review_module):
    driver = MagicMock()
    driver.current_url = "https://www.dmm.co.jp/age_check/=/?rurl=x"
    with patch.object(review_module, "handle_safe_mode", return_value=False):
        with patch.object(review_module, "get_doujin_reviews") as get_reviews:
            result = review_module.scrape_review_comments(
                "https://www.dmm.co.jp/dc/doujin/-/detail/=/cid=d_1/",
                driver,
                "doujin",
                "digital_doujin",
            )
    assert result == []
    get_reviews.assert_not_called()


@pytest.mark.parametrize(
    "floor",
    ["digital_doujin", "digital_doujin_bl", "digital_doujin_tl"],
)
def test_build_review_url_doujin_digital_floors_use_review_anchor(review_module, floor):
    url = "https://lovecul.dmm.co.jp/bl/-/detail/=/cid=d_659610/"
    assert review_module.build_review_url(url, "doujin", floor) == url + "#review_anchor"
    assert review_module.is_doujin_digital_floor("doujin", floor) is True


@pytest.mark.parametrize("floor", ["digital_doujin_bl", "digital_doujin_tl"])
def test_scrape_review_comments_routes_bltl_to_doujin_reviews(review_module, floor):
    driver = MagicMock()
    driver.current_url = "https://lovecul.dmm.co.jp/bl/-/detail/=/cid=d_659610/#review_anchor"
    product_url = "https://lovecul.dmm.co.jp/bl/-/detail/=/cid=d_659610/"
    expected = [{"rating": 5.0, "title": "t", "text": "body"}]
    with patch.object(review_module, "handle_safe_mode", return_value=True):
        with patch.object(review_module, "is_age_check_url", return_value=False):
            with patch.object(review_module, "WebDriverWait", return_value=MagicMock()):
                with patch.object(
                    review_module, "get_doujin_reviews", return_value=expected
                ) as get_doujin:
                    with patch.object(review_module, "get_video_reviews") as get_video:
                        result = review_module.scrape_review_comments(
                            product_url, driver, "doujin", floor
                        )
    assert result == expected
    get_doujin.assert_called_once()
    get_video.assert_not_called()
    driver.get.assert_called_once_with(product_url + "#review_anchor")


def test_scrape_review_comments_video_skips_when_age_gate_stuck(review_module):
    driver = MagicMock()
    driver.current_url = "https://www.dmm.co.jp/age_check/=/?rurl=x"
    with patch.object(review_module, "handle_safe_mode", return_value=False):
        with patch.object(review_module, "get_video_reviews") as get_reviews:
            result = review_module.scrape_review_comments(
                "https://video.dmm.co.jp/amateur/content/?id=x",
                driver,
                "digital",
                "videoa",
            )
    assert result == []
    get_reviews.assert_not_called()


def test_create_driver_sets_timeouts(review_module):
    fake_driver = MagicMock()
    fake_driver.command_executor = MagicMock()
    with patch.object(review_module, "Options", return_value=MagicMock()):
        with patch.object(review_module, "Service", return_value=MagicMock()):
            with patch.object(review_module, "chromedriver_path", return_value="chromedriver"):
                with patch.object(
                    review_module.webdriver, "Chrome", return_value=fake_driver
                ):
                    driver = review_module.create_driver()
    assert driver is fake_driver
    fake_driver.set_page_load_timeout.assert_called_once_with(
        review_module.PAGE_LOAD_TIMEOUT_SEC
    )
    fake_driver.set_script_timeout.assert_called_once_with(
        review_module.SCRIPT_TIMEOUT_SEC
    )
    fake_driver.command_executor.set_timeout.assert_called_once_with(
        review_module.COMMAND_TIMEOUT_SEC
    )


def test_age_check_url_uses_path_not_rurl_query(review_module):
    age_url = (
        "https://www.dmm.co.jp/age_check/=/"
        "?rurl=https%3A%2F%2Fvideo.dmm.co.jp%2Famateur%2Fcontent%2F%3Fid%3Dpai436"
    )
    product_url = "https://video.dmm.co.jp/amateur/content/?id=pai436"
    assert review_module.is_age_check_url(age_url) is True
    assert review_module.is_age_check_url(product_url) is False
    assert review_module.is_age_check_url(None) is False
    assert review_module.is_age_check_url("") is False
    assert review_module.is_video_dmm_host(age_url) is False
    assert review_module.is_video_dmm_host(product_url) is True
    assert review_module.is_book_dmm_host(
        "https://book.dmm.co.jp/detail/b123/"
    ) is True
    assert review_module.is_book_dmm_host(age_url) is False


def test_is_age_gate_synopsis(review_module):
    gate = "ここから先は、アダルト商品を扱うアダルトサイトとなります。18歳未満の方のアクセスは固くお断りします。"
    assert review_module.is_age_gate_synopsis(gate) is True
    assert review_module.is_age_gate_synopsis("交際2年の素人が初めてカメラの前で") is False
    assert review_module.is_age_gate_synopsis(None) is False
    assert review_module.is_age_gate_synopsis("") is False


def test_usable_saved_summary(review_module):
    gate = "ここから先は、アダルト商品を扱うアダルトサイトとなります。18歳未満の方のアクセスは固くお断りします。"
    assert review_module.usable_saved_summary(gate) is None
    assert review_module.usable_saved_summary("  ") is None
    assert review_module.usable_saved_summary(None) is None
    assert review_module.usable_saved_summary("作品固有のあらすじ") == "作品固有のあらすじ"


def test_format_genres_and_build_fallback_synopsis(review_module):
    assert review_module._format_genres(None) == ""
    assert review_module._format_genres("") == ""
    assert review_module._format_genres("素人 / カップル") == "素人 / カップル"
    assert review_module._format_genres(["素人", " ハイビジョン ", ""]) == "素人 / ハイビジョン"
    assert review_module._format_genres([{"name": "フェチ"}, {"name": ""}]) == "フェチ"
    assert review_module.build_fallback_synopsis() is None
    assert review_module.build_fallback_synopsis(auto_summary="  ") is None
    gate = "ここから先は、アダルト商品を扱うアダルトサイトとなります。18歳未満の方のアクセスは固くお断りします。"
    combined = review_module.build_fallback_synopsis(
        auto_summary="交際2年の素人が初めてカメラの前で。",
        title="みな",
        genres=["素人配信", "ハメ撮り"],
    )
    assert "タイトル: みな" in combined
    assert "ジャンル: 素人配信 / ハメ撮り" in combined
    assert "交際2年の素人" in combined
    title_only = review_module.build_fallback_synopsis(title="みな", genres=["素人"])
    assert title_only == "タイトル: みな\nジャンル: 素人"
    assert review_module.build_fallback_synopsis(auto_summary=gate, title="みな") == "タイトル: みな"


def test_try_video_dmm_synopsis_rejects_age_check_rurl(review_module):
    driver = MagicMock()
    driver.current_url = (
        "https://www.dmm.co.jp/age_check/=/"
        "?rurl=https%3A%2F%2Fvideo.dmm.co.jp%2Famateur%2Fcontent%2F%3Fid%3Dpai436"
    )
    meta = MagicMock()
    meta.get_attribute.return_value = (
        "ここから先は、アダルト商品を扱うアダルトサイトとなります。"
        "18歳未満の方のアクセスは固くお断りします。"
    )
    driver.find_element.return_value = meta
    driver.find_elements.return_value = []
    assert review_module._try_video_dmm_synopsis_block(driver) == ""
    driver.find_element.assert_not_called()


def test_try_video_dmm_synopsis_rejects_age_gate_meta(review_module):
    driver = MagicMock()
    driver.current_url = "https://video.dmm.co.jp/amateur/content/?id=pai436"
    driver.find_elements.return_value = []
    meta = MagicMock()
    meta.get_attribute.return_value = (
        "ここから先は、アダルト商品を扱うアダルトサイトとなります。"
        "18歳未満の方のアクセスは固くお断りします。"
    )
    driver.find_element.return_value = meta
    assert review_module._try_video_dmm_synopsis_block(driver) == ""


def test_try_video_dmm_synopsis_uses_xpath_block(review_module):
    driver = MagicMock()
    driver.current_url = "https://video.dmm.co.jp/av/content/?id=x"
    block = MagicMock()
    driver.find_elements.return_value = [block]
    driver.execute_script.return_value = "作品固有のあらすじがここに入っている。撮影と演出の見どころ。" * 2
    result = review_module._try_video_dmm_synopsis_block(driver)
    assert "作品固有のあらすじ" in result
    driver.find_element.assert_not_called()


def test_try_video_dmm_synopsis_skips_age_gate_xpath(review_module):
    driver = MagicMock()
    driver.current_url = "https://video.dmm.co.jp/amateur/content/?id=pai436"
    block = MagicMock()
    driver.find_elements.return_value = [block]
    driver.execute_script.return_value = (
        "ここから先は、アダルト商品を扱うアダルトサイトとなります。"
        "18歳未満の方のアクセスは固くお断りします。"
    )
    meta = MagicMock()
    meta.get_attribute.return_value = (
        "作品の見どころを40文字以上で具体的に書いた紹介文です。"
        "出演者と撮影環境にも触れている。"
    )
    driver.find_element.return_value = meta
    result = review_module._try_video_dmm_synopsis_block(driver)
    assert "見どころ" in result


def test_try_video_dmm_synopsis_accepts_product_meta(review_module):
    driver = MagicMock()
    driver.current_url = "https://video.dmm.co.jp/amateur/content/?id=pai436"
    driver.find_elements.return_value = []
    meta = MagicMock()
    meta.get_attribute.return_value = (
        "交際2年の素人カップルが初めてカメラの前で素顔を見せる。"
        "撮影環境や演出の方向性が具体的に書かれた紹介文。"
    )
    driver.find_element.return_value = meta
    result = review_module._try_video_dmm_synopsis_block(driver)
    assert "素人カップル" in result
    assert len(result) >= 40


def test_scrape_product_summary_aborts_on_age_check(review_module):
    driver = MagicMock()
    driver.current_url = (
        "https://www.dmm.co.jp/age_check/=/"
        "?rurl=https%3A%2F%2Fvideo.dmm.co.jp%2Famateur%2Fcontent%2F%3Fid%3Dpai436"
    )
    with patch.object(review_module, "handle_safe_mode", return_value=True) as handle:
        result = review_module.scrape_product_summary(
            "https://video.dmm.co.jp/amateur/content/?id=pai436",
            driver,
        )
    assert result == ""
    handle.assert_called_once()
    driver.get.assert_called_once()


def test_try_comic_synopsis_rejects_age_check_rurl(review_module):
    driver = MagicMock()
    driver.current_url = (
        "https://www.dmm.co.jp/age_check/=/?rurl=https%3A%2F%2Fbook.dmm.co.jp%2Fdetail%2Fx"
    )
    assert review_module._try_comic_synopsis_block(driver) == ""


def test_scrape_doujin_synopsis_aborts_on_age_check(review_module):
    driver = MagicMock()
    driver.current_url = "https://www.dmm.co.jp/age_check/=/?rurl=https://www.dmm.co.jp/dc/doujin/"
    with patch.object(review_module, "handle_safe_mode"):
        result = review_module.scrape_doujin_synopsis(
            driver,
            "https://www.dmm.co.jp/dc/doujin/-/detail/=/cid=d_1/",
        )
    assert result == ""
