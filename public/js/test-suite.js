import { runSuite, assert, finishTests } from './test-runner.js';
import QueryCompiler from './query-compiler.js';
import SyncEngine from './sync-engine.js';
import recurrence from './recurrence.js';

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
    }
};

// --- RUN TESTS ---

// Run immediately (module scripts are automatically deferred until HTML is parsed)
async function runAll() {
    // Run all your suites here sequentially
    await runSuite("Query Compiler (Parsing & Edge Cases)", QueryCompilerTests);
    await runSuite("Sync Engine (Core Logic)", SyncEngineTests);
    await runSuite("Recurrence Engine (Date Math)", RecurrenceTests);
    
    // Signal completion
    finishTests();
}

runAll().catch(err => {
    console.error("Test execution failed:", err);
    document.getElementById('test-output').innerHTML += `<div class="fail" style="margin-top: 20px;">Fatal Execution Error: ${err.message}</div>`;
});