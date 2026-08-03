/**
 * Async Business Rule — Event Management alert -> CF event intake.
 *
 * Install on the `em_alert` table:
 *   When:   async
 *   Insert: true
 *   Update: true
 *
 * Alerts are a different subsystem from incidents, not a variation on
 * them, which is why this is a second rule rather than a shared one on a
 * parent table. The field names differ (`severity` not `priority`,
 * `description` not `short_description`) and the volume profile is very
 * different: a flapping node can produce hundreds of alerts a minute
 * where incidents trickle.
 *
 * The `severity`/`state` filter below matters for that reason. Event
 * Management generates far more alerts than anyone wants forwarded, and
 * the cheapest place to drop the noise is before it leaves the instance
 * — every later filter still pays for the request.
 *
 * Prerequisites are the same as the incident rule: a "CF Event Intake"
 * REST Message with OAuth2 authentication, and the
 * `x_cf.event_intake_enabled` property.
 */
(function executeRule(current, previous /*null when async*/) {

    if (gs.getProperty('x_cf.event_intake_enabled', 'false') !== 'true') {
        return;
    }

    // ServiceNow severity is ascending in urgency as the number falls:
    // 1 = Critical, 2 = Major, 3 = Minor, 4 = Warning, 5 = OK/Info.
    // Forward Critical and Major by default; the threshold is a property
    // so it can be tightened during an incident storm without a code
    // change.
    var threshold = parseInt(gs.getProperty('x_cf.alert_severity_threshold', '2'), 10);
    var severity  = parseInt(current.getValue('severity'), 10);

    if (isNaN(severity) || severity > threshold) {
        return;
    }

    var body = {
        table:          current.getTableName(),
        sys_id:         current.getUniqueValue(),
        sys_updated_on: current.getValue('sys_updated_on'),
        operation:      previous ? 'update' : 'insert',
        number:         current.getValue('number'),
        state:          current.getValue('state'),
        severity:       current.getValue('severity'),
        source:         current.getValue('source'),
        node:           current.getValue('node'),
        type:           current.getValue('type'),
        resource:       current.getValue('resource'),
        metric_name:    current.getValue('metric_name'),
        description:    current.getValue('description'),
        // Present when Event Management has already raised an incident
        // for this alert; lets the platform correlate the two instead of
        // treating them as unrelated events.
        incident:       current.getValue('incident')
    };

    try {
        var request = new sn_ws.RESTMessageV2('CF Event Intake', 'post');
        request.setRequestBody(global.JSON.stringify(body));
        request.setRequestHeader('Content-Type', 'application/json');
        request.setRequestHeader('X-CF-Delivery-Id', gs.generateGUID());

        var response = request.execute();
        var status = response.getStatusCode();

        if (status >= 300) {
            gs.error('[cf-event-intake] ' + body.table + '/' + body.sys_id +
                     ' rejected with HTTP ' + status + ': ' + response.getBody());
        }
    } catch (err) {
        gs.error('[cf-event-intake] ' + body.table + '/' + body.sys_id +
                 ' failed to send: ' + err);
    }

})(current, previous);
