import pytest
from datetime import datetime
from cli.nlp_processor import parse, extract_recurrence_intent, generate_rrule

class TestTokenizerDateAndRecurrence:
    """Equivalent to dates.test.ts - Tokenizer (Date & Recurrence Separation)"""
    
    # Mock Reference Date: Wednesday, Nov 1st, 2023
    REF_DATE = datetime(2023, 11, 1, 12, 0, 0)

    def test_extract_tomorrow(self):
        result = parse("call mom tomorrow", ref_date=self.REF_DATE)
        assert result["due_date"] is not None
        # Nov 1 + 1 day = Nov 2
        assert result["due_date"].day == 2
        assert result["meta"]["date_text_matches"] == ["tomorrow"]

    def test_extract_next_friday(self):
        result = parse("party next friday", ref_date=self.REF_DATE)
        assert result["due_date"] is not None
        # Nov 1 is Wed. Next Fri is Nov 10. (Friday is weekday 4 in python)
        assert result["due_date"].weekday() == 4
        assert result["meta"]["date_text_matches"] == ["next friday"]

    def test_separates_explicit_date_and_recurrence(self):
        text = "buy cheese every 3w starting next sunday"
        result = parse(text, ref_date=self.REF_DATE)
        
        assert result["recurrence"]["frequency"] == "WEEKLY"
        assert result["recurrence"]["interval"] == 3
        assert result["recurrence"]["text"] == "every 3w"
        assert "next sunday" in result["meta"]["date_text_matches"]

    def test_handles_overlap_every_friday(self):
        text = "meeting every Friday"
        result = parse(text, ref_date=self.REF_DATE)
        
        assert result["recurrence"]["frequency"] == "WEEKLY"
        assert result["recurrence"]["text"].lower() == "every friday"
        assert len(result["meta"]["date_text_matches"]) == 1
        assert result["meta"]["date_text_matches"][0].lower() == "every friday"

    def test_handles_explicit_date_outside_recurrence(self):
        text = "meeting every Friday starting tomorrow"
        result = parse(text, ref_date=self.REF_DATE)
        
        assert result["recurrence"] is not None
        assert "tomorrow" in result["meta"]["date_text_matches"]

    def test_handles_overlapping_date_recurrence_intent(self):
        text = "send birthday present every jan 22"
        result = parse(text, ref_date=self.REF_DATE)
        
        assert result["recurrence"]["frequency"] == "YEARLY"
        assert result["recurrence"]["by_month"] == 1
        assert result["recurrence"]["by_month_day"] == 22
        assert "every jan 22" in result["meta"]["date_text_matches"]

    def test_returns_nulls_for_plain_text(self):
        text = "buy cheddar cheese"
        result = parse(text, ref_date=self.REF_DATE)
        assert result["due_date"] is None
        assert result["recurrence"] is None
        assert result["title"] == "buy cheddar cheese"

    def test_parse_modifications(self):
        result = parse("update title +@calls -@errands p1 clear due date")
        assert "calls" in result["label_add"]
        assert "errands" in result["label_remove"]
        assert result["priority"] == 1
        assert result["clear_due_date"] is True
        assert result["title"] == "update title"

    def test_parse_hierarchical_project(self):
        result = parse("buy milk #Groceries/Dairy p1")
        assert result["project_name"] == "Groceries/Dairy"
        assert result["title"] == "buy milk"
        assert result["priority"] == 1

    def test_parse_parent_and_order(self):
        res1 = parse("do laundry parent:chores123 top")
        assert res1["parent_id"] == "chores123"
        assert res1["order_pos"] == "top"
        assert res1["title"] == "do laundry"
        
        res2 = parse("do laundry parent:none bottom")
        assert res2["clear_parent"] is True
        assert res2["order_pos"] == "bottom"
        assert res2["title"] == "do laundry"

    def test_parse_relative_ordering(self):
        res1 = parse("do laundry before:abc1234 p2")
        assert res1["order_before"] == "abc1234"
        assert res1["order_after"] is None
        assert res1["title"] == "do laundry"
        assert res1["priority"] == 2
        
        res2 = parse("wash dishes after:xyz789")
        assert res2["order_after"] == "xyz789"
        assert res2["order_before"] is None
        assert res2["title"] == "wash dishes"


class TestParserTriggerRules:
    """Equivalent to parser.test.ts - Parser Trigger Rules & Complex Title Preservation"""
    
    REF_DATE = datetime(2025, 12, 23, 12, 0, 0) # Tuesday

    def test_preserve_time_without_trigger(self):
        input_text = "call mom at 2:15pm every 5 weeks starting next tuesday"
        result = parse(input_text, ref_date=self.REF_DATE)
        
        assert result["title"] == "call mom at 2:15pm"
        assert "every 5 weeks" in result["recurrence"]["text"]

    def test_ignore_adverbs_without_trigger(self):
        input_text = "make my task tracker be able to handle words like monthly, weekly without assigning a date"
        result = parse(input_text, ref_date=self.REF_DATE)
        
        assert result["due_date"] is None
        assert result["recurrence"] is None
        assert result["title"] == input_text

    def test_trigger_on_today(self):
        result = parse("buy milk today", ref_date=self.REF_DATE)
        assert result["due_date"] is not None
        assert result["title"] == "buy milk"

    def test_trigger_on_tomorrow(self):
        result = parse("call boss tomorrow", ref_date=self.REF_DATE)
        assert result["due_date"] is not None
        assert result["title"] == "call boss"

    def test_trigger_on_friday(self):
        result = parse("go to gym on Friday", ref_date=self.REF_DATE)
        assert result["due_date"] is not None
        assert result["title"] == "go to gym"

    def test_not_trigger_on_friday_without_prefix(self):
        input_text = "go to gym Friday"
        result = parse(input_text, ref_date=self.REF_DATE)
        assert result["due_date"] is None
        assert result["title"] == input_text

    def test_trigger_due_dec_25(self):
        result = parse("finish report due Dec 25", ref_date=self.REF_DATE)
        assert result["due_date"].month == 12
        assert result["due_date"].day == 25
        assert result["title"] == "finish report"

    def test_every_monday_recurrence(self):
        result = parse("water plants every Monday", ref_date=self.REF_DATE)
        assert result["recurrence"] is not None
        assert result["recurrence"]["text"].lower() == "every monday"
        assert result["title"] == "water plants"

    def test_complex_title_preservation(self):
        input_text = "Meeting at 5pm on Wednesday"
        result = parse(input_text, ref_date=self.REF_DATE)
        
        assert result["title"] == "Meeting at 5pm"
        assert result["due_date"].weekday() == 2 # Wednesday


class TestRecurrenceRegexEngine:
    """Equivalent to recurrence.test.ts - Recurrence Regex Engine"""
    
    def test_shorthand_patterns(self):
        res1 = extract_recurrence_intent("buy cheese every 3w")
        assert res1["frequency"] == "WEEKLY"
        assert res1["interval"] == 3
        assert res1["type"] == "absolute"

        res2 = extract_recurrence_intent("water plants every 2d")
        assert res2["frequency"] == "DAILY"
        assert res2["interval"] == 2
        assert res2["type"] == "absolute"

    def test_relative_patterns(self):
        res1 = extract_recurrence_intent("water plants every! 3 days")
        assert res1["frequency"] == "DAILY"
        assert res1["interval"] == 3
        assert res1["type"] == "relative"

    def test_standard_unit_patterns(self):
        res1 = extract_recurrence_intent("meditate every day")
        assert res1["frequency"] == "DAILY"
        assert res1["interval"] == 1

        res2 = extract_recurrence_intent("cleaning every 2 weeks")
        assert res2["frequency"] == "WEEKLY"
        assert res2["interval"] == 2

    def test_adverbs(self):
        res = extract_recurrence_intent("standup daily")
        assert res["frequency"] == "DAILY"
        assert res["interval"] == 1
        assert res["type"] == "absolute"

    def test_complex_day_patterns(self):
        res1 = extract_recurrence_intent("trash every tuesday")
        assert res1["frequency"] == "WEEKLY"
        assert res1["by_day"] == "TU"

        res2 = extract_recurrence_intent("take calls every other third thursday of the month")
        assert res2["frequency"] == "MONTHLY"
        assert res2["interval"] == 2
        assert res2["by_day"] == "3TH"

        res3 = extract_recurrence_intent("payroll every last friday")
        assert res3["frequency"] == "MONTHLY"
        assert res3["by_day"] == "-1FR"

    def test_specific_yearly_dates(self):
        res1 = extract_recurrence_intent("send birthday present every jan 22")
        assert res1["frequency"] == "YEARLY"
        assert res1["by_month"] == 1
        assert res1["by_month_day"] == 22

    def test_no_match(self):
        res = extract_recurrence_intent("buy cheddar cheese at the grocery store")
        assert res is None


class TestRRuleMapper:
    """Equivalent to rrule.test.ts - RRULE Mapper"""
    
    START_DATE = datetime(2024, 1, 1, 0, 0, 0) # Monday

    def test_simple_weekly_rule(self):
        intent = {"type": "absolute", "frequency": "WEEKLY", "interval": 1}
        rrule = generate_rrule(intent, self.START_DATE)
        assert "FREQ=WEEKLY" in rrule
        assert "INTERVAL=1" in rrule

    def test_complex_3rd_thursday_rule(self):
        intent = {"type": "absolute", "frequency": "MONTHLY", "interval": 1, "by_day": "3TH"}
        rrule = generate_rrule(intent, self.START_DATE)
        assert "FREQ=MONTHLY" in rrule
        assert "BYDAY=+3TH" in rrule or "BYDAY=3TH" in rrule 

    def test_yearly_by_month_day_rule(self):
        intent = {"type": "absolute", "frequency": "YEARLY", "interval": 1, "by_month": 1, "by_month_day": 22}
        rrule = generate_rrule(intent, self.START_DATE)
        assert "FREQ=YEARLY" in rrule
        assert "BYMONTH=1" in rrule
        assert "BYMONTHDAY=22" in rrule


class TestDueColon:
    REF_DATE = datetime(2026, 12, 4, 12, 0, 0)

    def test_due_colon_iso(self):
        res = parse("Meet due:2026-12-15", ref_date=self.REF_DATE)
        assert res["title"] == "Meet"
        assert res["due_date"] is not None
        assert res["due_date"].strftime("%Y-%m-%d") == "2026-12-15"

    def test_due_colon_tomorrow(self):
        res = parse("Meet due:tomorrow", ref_date=self.REF_DATE)
        assert res["title"] == "Meet"
        assert res["due_date"] is not None
        assert res["due_date"].strftime("%Y-%m-%d") == "2026-12-05"

    @pytest.mark.parametrize("text", ["due none", "due:clear", "no due date"])
    def test_clear_due_variants(self, text):
        res = parse(text, ref_date=self.REF_DATE)
        assert res["clear_due_date"] is True
        assert res["meta"]["unparsed"] == ""

    def test_unparsed_leftover_text(self):
        res = parse("Business p2", ref_date=self.REF_DATE)
        assert res["priority"] == 2
        assert res["meta"]["unparsed"] == "Business"

    def test_unparsed_empty_when_all_consumed(self):
        res = parse("+@x -@y p1 due tomorrow", ref_date=self.REF_DATE)
        assert res["priority"] == 1
        assert "x" in res["label_add"]
        assert "y" in res["label_remove"]
        assert res["due_date"] is not None
        assert res["meta"]["unparsed"] == ""


class TestPrecision:
    REF_DATE = datetime(2026, 12, 4, 12, 0, 0)  # Friday

    def test_date_range_with_explicit_due(self):
        res = parse("Book trip from January 20-21 due wednesday", ref_date=self.REF_DATE)
        assert res["title"] == "Book trip from January 20-21"
        assert res["due_date"] is not None
        assert res["due_date"].strftime("%Y-%m-%d") == "2026-12-09"

    def test_quoted_literal_preserves_today(self):
        res = parse('"Read the Today show transcript"', ref_date=self.REF_DATE)
        assert res["title"] == "Read the Today show transcript"
        assert res["due_date"] is None

    def test_mid_sentence_today_stays_in_title(self):
        res = parse("Read the Today show transcript", ref_date=self.REF_DATE)
        assert res["title"] == "Read the Today show transcript"
        assert res["due_date"] is None

    def test_leading_top_not_position(self):
        res = parse("Top priority: call mom", ref_date=self.REF_DATE)
        assert res["title"] == "Top priority: call mom"
        assert res["order_pos"] is None

    def test_trailing_top_sets_position(self):
        res = parse("call mom top", ref_date=self.REF_DATE)
        assert res["title"] == "call mom"
        assert res["order_pos"] == "top"

    def test_plan_next_steps_no_date(self):
        res = parse("Plan next steps for launch", ref_date=self.REF_DATE)
        assert res["title"] == "Plan next steps for launch"
        assert res["due_date"] is None

    def test_pay_rent_every_month(self):
        res = parse("Pay rent every month", ref_date=self.REF_DATE)
        assert res["title"] == "Pay rent"
        assert res["recurrence"] is not None
        assert res["recurrence"]["frequency"] == "MONTHLY"

    def test_weekly_every_monday(self):
        res = parse("Weekly every monday", ref_date=self.REF_DATE)
        assert res["title"] == "Weekly"
        assert res["due_date"] is not None
        assert res["due_date"].strftime("%Y-%m-%d") == "2026-12-07"
        assert res["recurrence"] is not None
        assert res["recurrence"]["frequency"] == "WEEKLY"

    def test_explicit_due_wins_over_earlier_dates(self):
        res = parse("Meet Dec 10 re: Dec 20 plan due Dec 15", ref_date=self.REF_DATE)
        assert res["title"] == "Meet Dec 10 re: Dec 20 plan"
        assert res["due_date"] is not None
        assert res["due_date"].strftime("%Y-%m-%d") == "2026-12-15"

    def test_on_friday_sets_friday(self):
        res = parse("go to gym on Friday", ref_date=self.REF_DATE)
        assert res["title"] == "go to gym"
        assert res["due_date"] is not None
        assert res["due_date"].weekday() == 4