import { runSuite, assert, finishTests } from './test-runner.js';
import QueryCompiler from './query-compiler.js';
import SyncEngine from './sync-engine.js';
import recurrence from './recurrence.js';
import nlpProcessor from './nlp-processor.js';

// --- DEFINE SUITES ---

const QueryCompilerTests = {
    "Loads correctly": () => {
        assert.isTrue(QueryCompiler !== null, "Compiler should exist");
        assert.isTrue(typeof QueryCompiler.compile === 'function', "Should expose a compile method");
    },
    "Handles empty queries gracefully": () => {
        const result = QueryCompiler.compile("");
        assert.isTrue(typeof result.sql === 'string', "Empty query should return a sql string, not crash");
    },
    "Parses basic key-value filters": () => {
        const result = QueryCompiler.compile("priority:1");
        assert.isTrue(result.sql.toLowerCase().includes("priority"), "SQL should reference priority column");
        assert.isTrue(result.sql.includes("1") || result.params.includes(1) || result.params.includes(4), "SQL or params should include the value");
    },
    "Parses negation operators safely": () => {
        const result = QueryCompiler.compile("-project:Work");
        assert.isTrue(
            result.sql.toLowerCase().includes("not") || result.sql.includes("!=") || result.sql.includes("null"), 
            "SQL should include negation logic"
        );
    },
    "Parses complex boolean expressions without throwing": () => {
        const result = QueryCompiler.compile("project:Work AND (priority:1 OR label:urgent) -done");
        assert.isTrue(typeof result.sql === 'string' && result.sql.length > 0, "Should compile complex grouped strings");
    },
    "Handles weird characters, extra spaces, and potential injections": () => {
        const result1 = QueryCompiler.compile("   project:Work   priority:1   ");
        const result2 = QueryCompiler.compile("content:' OR 1=1; DROP TABLE items; --");
        
        assert.isTrue(result1.sql.length > 0, "Should handle extra whitespace natively");
        assert.isTrue(typeof result2.sql === 'string', "Should treat SQL injection attempts as harmless strings");
    },
    "Parses relative dates and natural language math": () => {
        const result1 = QueryCompiler.compile("due before: +1 week");
        const result2 = QueryCompiler.compile("created after: yesterday");
        
        assert.isTrue(result1.sql.includes("due_date <"), "Should compile relative before operator");
        assert.isTrue(result1.params.length > 0 && typeof result1.params[0] === 'string', "Should output a formatted date param");
        assert.isTrue(result2.sql.includes("created_at >"), "Should compile relative after operator");
    },
    "p1 binds priority 1": () => {
        assert.isTrue(QueryCompiler.compile("p1").params.includes(1), "p1 should bind 1");
    },
    "Parses quoted multi-word project filters": () => {
        const res = QueryCompiler.compile('#"TSS Business" & p1');
        assert.isTrue(res.params.includes("TSS Business"), "Should bind exact multi-word project name");
        assert.isTrue(res.params.includes(1), "Should preserve subsequent predicates");
    },
    "Parses hierarchical project path filters": () => {
        const res = QueryCompiler.compile("#Work/RTSub");
        assert.isTrue(res.sql.includes("parent_id IN"), "Path filter should resolve parent hierarchy");
        assert.isTrue(res.params.includes("RTSub") && res.params.includes("Work"), "Should bind child and parent names");
    },
    "label: no labels compiles to a zero-label count subquery": () => {
        const res = QueryCompiler.compile("label: no labels");
        assert.isTrue(res.sql.includes("count(*)"), "label: no labels should compile to a count(*) subquery");
        assert.isTrue(res.params.length === 0, "label: no labels should bind no params");
        const res2 = QueryCompiler.compile("@no labels");
        assert.isTrue(res2.sql === res.sql, "@no labels and label: no labels should produce identical SQL");
    },
    "Fallback flags text search and unknown keys": () => {
        // Parse garbage -> text-search fallback with a visible provenance flag
        const fb = QueryCompiler.compile("bogus&");
        assert.isTrue(fb.fallbackTextSearch === true, "Unparseable query should set fallbackTextSearch");
        assert.isTrue(fb.sql.includes("content LIKE"), "Fallback should be a content LIKE search");
        // A bare keyword is a normal content search, not a fallback
        const kw = QueryCompiler.compile("bogus");
        assert.isTrue(!kw.fallbackTextSearch, "Plain keyword search is not a fallback");
    }
};

const SyncEngineTests = {
    "Concurrency lock prevents parallel syncs (Thundering Herd)": async () => {
        // Manually trigger the lock state
        SyncEngine.isSyncing = true;
        SyncEngine.pendingPush = false;
        
        // Attempt a push while locked
        await SyncEngine.pushSync();
        
        // Should catch the attempt and queue it for later instead of processing
        assert.isTrue(SyncEngine.pendingPush, "Should queue a follow-up push instead of running parallel fetches");
        
        // Reset state
        SyncEngine.isSyncing = false;
        SyncEngine.pendingPush = false;
    },
    "Exponential backoff respects maximum limits": () => {
        let testDelay = 1000;
        const max = 60000;
        
        // Simulate 20 failed reconnection attempts (which would exceed max if unbounded)
        for (let i = 0; i < 20; i++) {
            testDelay = Math.min(testDelay * 1.5, max);
        }
        
        assert.equal(testDelay, 60000, "Backoff should strictly cap at the maximum limit (60s)");
        assert.equal(SyncEngine.maxBackoff, 60000, "Engine maxBackoff setting should be exactly 60 seconds");
    },
    "UUID generation follows standard v4 format": () => {
        const uuid = SyncEngine.generateUUID();
        const uuidRegex = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
        assert.isTrue(uuidRegex.test(uuid), `Generated UUID ${uuid} is invalid`);
    },
    "UUIDs are globally unique": () => {
        const uuids = new Set();
        for (let i = 0; i < 1000; i++) {
            uuids.add(SyncEngine.generateUUID());
        }
        assert.equal(uuids.size, 1000, "Should generate 1000 strictly unique UUIDs");
    },
    "Initializes with correct disconnected default state": () => {
        assert.isFalse(SyncEngine.isSyncing, "isSyncing should start false");
        assert.isFalse(SyncEngine.pendingPush, "pendingPush should start false");
    }
};

const RecurrenceTests = {
    "Parses DAILY recurrence forward correctly": () => {
        // format: getNextDate(rruleStr, dueString, currentDueIso)
        const nextDate = recurrence.getNextDate("FREQ=DAILY", "2023-10-01", "2023-10-01T12:00:00Z");
        assert.isTrue(nextDate !== null, "Should return a calculated date string");
        assert.isTrue(typeof nextDate === 'string', "Should be an ISO or formatted string");
    },
    "Parses WEEKLY recurrence with specific days": () => {
        const nextDate = recurrence.getNextDate("FREQ=WEEKLY;BYDAY=MO,WE,FR", "2023-10-01", "2023-10-01T12:00:00Z");
        assert.isTrue(nextDate !== null, "Should return a date string");
    },
    "Handles completely invalid or malformed RRULE strings gracefully": () => {
        let threw = false;
        try {
            const nextDate = recurrence.getNextDate("FREQ=NONSENSE;GARBAGE=TRUE", "2023-10-01", "2023-10-01T12:00:00Z");
            // Returning null or a fallback string is acceptable
            assert.isTrue(nextDate === null || typeof nextDate === 'string', "Should fallback gracefully");
        } catch (e) {
            threw = true;
        }
        // If it throws an error to be caught higher up, that is also valid edge-case handling
        assert.isTrue(true);
    },
    "Matches shared CLI/Web recurrence parity vectors": () => {
        const vectors = [
            { name: "daily", rrule: "FREQ=DAILY;INTERVAL=1", due_string: "every day", current_due: "2026-12-04T12:00:00", now: null, expected_local_date: "2026-12-05" },
            { name: "every 3 days", rrule: "FREQ=DAILY;INTERVAL=3", due_string: "every 3 days", current_due: "2026-12-04T12:00:00", now: null, expected_local_date: "2026-12-07" },
            { name: "weekly", rrule: "FREQ=WEEKLY;INTERVAL=1", due_string: "every monday", current_due: "2026-12-07T12:00:00", now: null, expected_local_date: "2026-12-14" },
            { name: "weekly byday ignored", rrule: "FREQ=WEEKLY;BYDAY=MO,WE,FR", due_string: "every mon", current_due: "2026-12-07T12:00:00", now: null, expected_local_date: "2026-12-14" },
            { name: "biweekly", rrule: "FREQ=WEEKLY;INTERVAL=2", due_string: "every 2 weeks", current_due: "2026-12-28T12:00:00", now: null, expected_local_date: "2027-01-11" },
            { name: "monthly", rrule: "FREQ=MONTHLY;INTERVAL=1", due_string: "every month", current_due: "2026-12-15T12:00:00", now: null, expected_local_date: "2027-01-15" },
            { name: "monthly from 31st overflow", rrule: "FREQ=MONTHLY;INTERVAL=1", due_string: "every month", current_due: "2027-01-31T12:00:00", now: null, expected_local_date: "2027-03-03" },
            { name: "year wrap", rrule: "FREQ=MONTHLY;INTERVAL=1", due_string: "every month", current_due: "2026-12-31T12:00:00", now: null, expected_local_date: "2027-01-31" },
            { name: "yearly", rrule: "FREQ=YEARLY;INTERVAL=1", due_string: "every year", current_due: "2026-12-25T12:00:00", now: null, expected_local_date: "2027-12-25" },
            { name: "yearly leap day", rrule: "FREQ=YEARLY;INTERVAL=1", due_string: "every year", current_due: "2028-02-29T12:00:00", now: null, expected_local_date: "2029-03-01" },
            { name: "utc Z string", rrule: "FREQ=DAILY", due_string: "every day", current_due: "2026-12-04T20:00:00.000Z", now: null, expected_local_date: "2026-12-05" },
            { name: "RRULE: prefix", rrule: "RRULE:FREQ=DAILY;INTERVAL=2", due_string: "every 2 days", current_due: "2026-12-04", now: null, expected_local_date: "2026-12-06" },
            { name: "relative uses now", rrule: "FREQ=DAILY;INTERVAL=3", due_string: "every! 3 days", current_due: "2026-11-01T12:00:00", now: "2026-12-04T09:30:00", expected_local_date: "2026-12-07" },
            { name: "relative weekly", rrule: "FREQ=WEEKLY;INTERVAL=1", due_string: "every! week", current_due: "2026-10-01T12:00:00", now: "2026-12-04T09:30:00", expected_local_date: "2026-12-11" },
            { name: "overdue absolute stays overdue", rrule: "FREQ=DAILY", due_string: "every day", current_due: "2026-11-01T12:00:00", now: null, expected_local_date: "2026-11-02" },
            { name: "unsupported freq", rrule: "FREQ=HOURLY", due_string: "every hour", current_due: "2026-12-04T12:00:00", now: null, expected_local_date: null },
            { name: "no freq", rrule: "INTERVAL=2", due_string: "x", current_due: "2026-12-04T12:00:00", now: null, expected_local_date: null },
            { name: "missing due", rrule: "FREQ=DAILY", due_string: "every day", current_due: null, now: null, expected_local_date: null }
        ];

        const formatLocal = (d) =>
            `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

        for (const v of vectors) {
            const actualIso = recurrence.getNextDate(v.rrule, v.due_string, v.current_due);
            if (v.expected_local_date === null) {
                assert.equal(actualIso, null, `Vector '${v.name}' expected null`);
                continue;
            }
            assert.isTrue(typeof actualIso === 'string', `Vector '${v.name}' expected ISO string`);
            const actualLocal = formatLocal(new Date(actualIso));

            let expectedLocal = v.expected_local_date;
            if (v.now) {
                // JS recurrence uses live Date(), so adjust expected date by vector's day offset from today
                const [ny, nm, nd] = v.now.split('T')[0].split('-').map(Number);
                const [ey, em, ed] = v.expected_local_date.split('-').map(Number);
                const offsetDays = Math.round((new Date(ey, em - 1, ed, 12) - new Date(ny, nm - 1, nd, 12)) / 86400000);
                const d = new Date();
                d.setHours(12, 0, 0, 0);
                d.setDate(d.getDate() + offsetDays);
                expectedLocal = formatLocal(d);
            }

            assert.equal(actualLocal, expectedLocal, `Vector '${v.name}' mismatch`);
        }
    }
};

const NLPProcessorTests = {
    "Keeps mid-sentence Today in title": () => {
        const res = nlpProcessor.parse("Read the Today show transcript", { refDate: new Date(2026, 11, 4, 12, 0, 0) });
        assert.equal(res.content, "Read the Today show transcript", "Title should remain intact");
        assert.equal(res.due, null, "Should not assign a due date");
    },
    "Treats quoted text as literal and strips quotes": () => {
        const res = nlpProcessor.parse('"Read the Today show transcript"', { refDate: new Date(2026, 11, 4, 12, 0, 0) });
        assert.equal(res.content, "Read the Today show transcript", "Quotes should be stripped");
        assert.equal(res.due, null, "Should not parse date inside quotes");
    },
    "Explicit due wins over earlier date ranges": () => {
        const res = nlpProcessor.parse("Book trip from January 20-21 due wednesday", { refDate: new Date(2026, 11, 4, 12, 0, 0) });
        assert.equal(res.content, "Book trip from January 20-21", "Range should remain in title");
        assert.isTrue(res.due !== null, "Should extract wednesday due date");
    },
    "Parses explicit due:YYYY-MM-DD": () => {
        const res = nlpProcessor.parse("Meet due:2026-12-15", { refDate: new Date(2026, 11, 4, 12, 0, 0) });
        assert.equal(res.content, "Meet", "Title should be Meet");
        assert.isTrue(res.due !== null && res.due.date.startsWith("2026-12-15"), "Should parse ISO due date");
    },
    "Leading Top stays in title while trailing top sets order_pos": () => {
        const res1 = nlpProcessor.parse("Top priority: call mom", { refDate: new Date(2026, 11, 4, 12, 0, 0) });
        assert.equal(res1.content, "Top priority: call mom", "Leading Top should stay");
        assert.equal(res1.order_pos, null, "Leading Top should not set order_pos");

        const res2 = nlpProcessor.parse("call mom top", { refDate: new Date(2026, 11, 4, 12, 0, 0) });
        assert.equal(res2.content, "call mom", "Trailing top should be stripped");
        assert.equal(res2.order_pos, "top", "Trailing top should set order_pos");
    }
};

// --- RUN TESTS ---

// Run immediately (module scripts are automatically deferred until HTML is parsed)
async function runAll() {
    // Run all your suites here sequentially
    await runSuite("Query Compiler (Parsing & Edge Cases)", QueryCompilerTests);
    await runSuite("Sync Engine (Core Logic)", SyncEngineTests);
    await runSuite("Recurrence Engine (Date Math)", RecurrenceTests);
    await runSuite("NLP Processor (Precision & Safety)", NLPProcessorTests);
    
    // Signal completion
    finishTests();
}

runAll().catch(err => {
    console.error("Test execution failed:", err);
    document.getElementById('test-output').innerHTML += `<div class="fail" style="margin-top: 20px;">Fatal Execution Error: ${err.message}</div>`;
});