/**
 * Simple Recurrence Engine
 * Calculates the next due date based on an RRULE string and completion logic.
 */
class Recurrence {
    
    /**
     * Calculate next date
     * @param {string} rruleStr - The iCal RRULE string (e.g. "FREQ=WEEKLY;INTERVAL=1")
     * @param {string} dueString - The original natural text (e.g. "every! 3 days")
     * @param {string} currentDueIso - The ISO string of the current due date
     * @returns {string|null} - The next due ISO date, or null if invalid
     */
    getNextDate(rruleStr, dueString, currentDueIso) {
        if (!rruleStr || !currentDueIso) return null;

        // Clean RRULE prefix if present (e.g. from iCal libraries)
        const cleanRrule = rruleStr.replace(/^RRULE:/i, '');

        const isRelative = dueString && dueString.includes('!');
        let basisDate;

        if (isRelative) {
            // Relative recurrence is based on "Now"
            basisDate = new Date();
        } else {
            // Absolute recurrence is based on the previous due date.
            // CRITICAL FIX: We must treat the ISO string as a "Calendar Date" rather than a UTC timestamp.
            // If we use new Date("2023-10-27T00:00:00Z") in a timezone like EST (UTC-5), 
            // it becomes Oct 26th 19:00. Setting hours to 12 makes it Oct 26th Noon.
            // Adding 1 day makes it Oct 27th (Today), causing the bug where tasks don't advance.
            try {
                const datePart = currentDueIso.split('T')[0]; // "2023-10-27"
                const [y, m, d] = datePart.split('-').map(num => parseInt(num, 10));
                
                // Construct a Local Date for that calendar day
                // Month is 0-indexed in JS
                basisDate = new Date(y, m - 1, d);
            } catch (e) {
                console.warn("Recurrence: Invalid ISO date", currentDueIso);
                return null;
            }
        }
        
        // Reset time to noon (12:00) to ensure simple addition of "24 hours" (or multiples)
        // lands us safely in the next day, avoiding Daylight Savings Time shifts 
        // that might happen if we stuck to Midnight.
        basisDate.setHours(12, 0, 0, 0); 

        const params = this.parseRRule(cleanRrule);
        if (!params.FREQ) return null;

        const interval = params.INTERVAL ? parseInt(params.INTERVAL) : 1;
        const nextDate = new Date(basisDate);

        switch (params.FREQ) {
            case 'DAILY':
                nextDate.setDate(nextDate.getDate() + interval);
                break;
                
            case 'WEEKLY':
                nextDate.setDate(nextDate.getDate() + (interval * 7));
                break;
                
            case 'MONTHLY':
                nextDate.setMonth(nextDate.getMonth() + interval);
                break;
                
            case 'YEARLY':
                nextDate.setFullYear(nextDate.getFullYear() + interval);
                break;
                
            default:
                console.warn("Unsupported Recurrence FREQ:", params.FREQ);
                return null;
        }

        return nextDate.toISOString();
    }

    parseRRule(rrule) {
        const result = {};
        if (!rrule) return result;
        
        rrule.split(';').forEach(part => {
            const [key, value] = part.split('=');
            if (key && value) {
                result[key] = value;
            }
        });
        return result;
    }
}

export default new Recurrence();