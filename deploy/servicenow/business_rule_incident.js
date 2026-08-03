/**
 * Async Business Rule — incident -> CF event intake.
 *
 * Install on the `incident` table:
 *   When:   async
 *   Insert: true
 *   Update: true
 *
 * Why async: a synchronous rule runs inside the user's transaction, so a
 * slow or unreachable endpoint would make agents wait for an incident to
 * save. Async runs after commit, and ServiceNow retries the job on
 * failure — which is one of the reasons the platform side must dedupe.
 *
 * The POST goes to the client's own API Gateway (see
 * deploy/client-aws/servicenow-event-intake), authenticated with an
 * OAuth2 bearer token from the client's IdP. The platform is not
 * reachable from here and holds no credential in this direction.
 *
 * Prerequisites:
 *   - REST Message "CF Event Intake" with an HTTP method named "post",
 *     endpoint set to the module's `ingress_url` output, and its
 *     Authentication set to the OAuth2 client-credentials profile.
 *   - System property `x_cf.event_intake_enabled` (true/false) so the
 *     integration can be switched off without deactivating the rule.
 */
(function executeRule(current, previous /*null when async*/) {

    if (gs.getProperty('x_cf.event_intake_enabled', 'false') !== 'true') {
        return;
    }

    // `previous` is null on insert. Send the distinction explicitly:
    // deriving it downstream from timestamps is guesswork, and a
    // consumer that treats a first sighting as an update behaves
    // differently (e.g. skipping triage).
    var operation = previous ? 'update' : 'insert';

    var body = {
        table:             current.getTableName(),
        sys_id:            current.getUniqueValue(),
        // Pairs with sys_id to form the platform's dedup key, so it must
        // be the *record's* stamp, not the time this rule happened to run.
        sys_updated_on:    current.getValue('sys_updated_on'),
        operation:         operation,
        number:            current.getValue('number'),
        state:             current.getValue('state'),
        priority:          current.getValue('priority'),
        severity:          current.getValue('severity'),
        category:          current.getValue('category'),
        assignment_group:  current.getDisplayValue('assignment_group'),
        short_description: current.getValue('short_description'),
        opened_at:         current.getValue('opened_at')
    };

    try {
        var request = new sn_ws.RESTMessageV2('CF Event Intake', 'post');
        request.setRequestBody(global.JSON.stringify(body));
        request.setRequestHeader('Content-Type', 'application/json');
        // Correlates this delivery with the platform-side run in logs.
        // It is NOT the dedup key: a retry mints a new one, which is
        // exactly why dedup keys off the record instead.
        request.setRequestHeader('X-CF-Delivery-Id', gs.generateGUID());

        var response = request.execute();
        var status = response.getStatusCode();

        if (status >= 300) {
            // Logged, not thrown: throwing from an async rule buys
            // nothing here, and the log line is what an operator greps
            // for when reconciling against the platform.
            gs.error('[cf-event-intake] ' + body.table + '/' + body.sys_id +
                     ' rejected with HTTP ' + status + ': ' + response.getBody());
        }
    } catch (err) {
        gs.error('[cf-event-intake] ' + body.table + '/' + body.sys_id +
                 ' failed to send: ' + err);
    }

})(current, previous);
