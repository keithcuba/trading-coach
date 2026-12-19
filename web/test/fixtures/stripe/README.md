Stripe webhook events in the shape the Stripe CLI sends (`stripe trigger <event>`,
`stripe events resend`), trimmed to the fields the app reads plus the event envelope.
`__TRADER_ID__` is replaced with a test trader's id; tests sign the body with
`stripe.webhooks.generateTestHeaderString` and a test-only webhook secret.
Synthetic ids only.
