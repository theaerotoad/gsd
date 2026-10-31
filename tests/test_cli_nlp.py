import pytest
from datetime import datetime

# We will implement these functions in cli/nlp_processor.py to pass these tests.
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
        # Nov 1 is Wed. Next Fri is Nov 10.
        # Python weekday(): Monday=0, Friday=4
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
        # Chrono shouldn't steal Friday from "every Friday"
        text = "meeting every Friday"
        result = parse(text, ref_date=self.REF_DATE)
        
        assert result["recurrence"]["frequency"] == "WEEKLY"
        assert result["recurrence"]["text"].lower() == "every friday"
        # Since it's purely recurring, it shouldn't separately extract "Friday" as an explicit override date
        # (Though dueDate will be set to the first Friday)
        assert len(result["meta"]["date_text_matches"]) == 1
        assert result["meta"]["date_text_matches"][0].lower() == "every friday"

    def test_handles_explicit_date_outside_recurrence(self):
        text = "meeting every Friday starting tomorrow"
        result = parse(text, ref_date=self.REF_DATE)
        
        assert result["recurrence"] is not None
        assert "tomorrow" in result["meta"]["date_text_matches"]

    def test_handles_overlapping_date_recurrence_intent(self):
        # "Jan 22" is both the recurrence definition and the date.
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
        # "on Wednesday" is the trigger, "at 5pm" is just title text
        input_text = "Meeting at 5pm on Wednesday"
        result = parse(input_text, ref_date=self.REF_DATE)
        
        assert result["title"] == "Meeting at 5pm"
        # Python weekday(): Wednesday=2
        assert result["due_date"].weekday() == 2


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

        res2 = extract_recurrence_intent("call mom every! 3w")
        assert res2["frequency"] == "WEEKLY"
        assert res2["interval"] == 3
        assert res2["type"] == "relative"

    def test_standard_unit_patterns(self):
        res1 = extract_recurrence_intent("meditate every day")
        assert res1["frequency"] == "DAILY"
        assert res1["interval"] == 1

        res2 = extract_recurrence_intent("cleaning every 2 weeks")
        assert res2["frequency"] == "WEEKLY"
        assert res2["interval"] == 2

        res3 = extract_recurrence_intent("pay bills every other week")
        assert res3["frequency"] == "WEEKLY"
        assert res3["interval"] == 2

    def test_adverbs(self):
        res = extract_recurrence_intent("standup daily")
        assert res["frequency"] == "DAILY"
        assert res["interval"] == 1
        assert res["type"] == "absolute"

    def test_complex_day_patterns(self):
        res1 = extract_recurrence_intent("trash every tuesday")
        assert res1["frequency"] == "WEEKLY"
        assert res1["interval"] == 1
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
        assert res1["type"] == "absolute"

        res2 = extract_recurrence_intent("renew license every! october 5th")
        assert res2["frequency"] == "YEARLY"
        assert res2["by_month"] == 10
        assert res2["by_month_day"] == 5
        assert res2["type"] == "relative"

    def test_no_match(self):
        res = extract_recurrence_intent("buy cheddar cheese at the grocery store")
        assert res is None


class TestRRuleMapper:
    """Equivalent to rrule.test.ts - RRULE Mapper"""
    
    START_DATE = datetime(2024, 1, 1, 0, 0, 0) # Monday

    def test_simple_weekly_rule(self):
        intent = {
            "type": "absolute",
            "frequency": "WEEKLY",
            "interval": 1
        }
        rrule = generate_rrule(intent, self.START_DATE)
        assert "FREQ=WEEKLY" in rrule
        assert "INTERVAL=1" in rrule

    def test_complex_3rd_thursday_rule(self):
        intent = {
            "type": "absolute",
            "frequency": "MONTHLY",
            "interval": 1,
            "by_day": "3TH"
        }
        rrule = generate_rrule(intent, self.START_DATE)
        assert "FREQ=MONTHLY" in rrule
        # Handle either BYDAY=+3TH or BYDAY=3TH depending on Python dateutil serialization
        assert "BYDAY=+3TH" in rrule or "BYDAY=3TH" in rrule 

    def test_yearly_by_month_day_rule(self):
        intent = {
            "type": "absolute",
            "frequency": "YEARLY",
            "interval": 1,
            "by_month": 1,
            "by_month_day": 22
        }
        rrule = generate_rrule(intent, self.START_DATE)
        assert "FREQ=YEARLY" in rrule
        assert "BYMONTH=1" in rrule
        assert "BYMONTHDAY=22" in rrule

    def test_negative_ordinal_rule(self):
        intent = {
            "type": "absolute",
            "frequency": "MONTHLY",
            "interval": 1,
            "by_day": "-1FR"
        }
        rrule = generate_rrule(intent, self.START_DATE)
        assert "FREQ=MONTHLY" in rrule
        assert "BYDAY=-1FR" in rrule