# Security

This app switches real equipment (heaters, pumps, the hot tub) and holds an iAqualink
login, so please report security problems privately.

## Reporting

Use **[Report a vulnerability](https://github.com/kleintech/jandy-home-webui/security/advisories/new)**
on this repository (GitHub private vulnerability reporting). Please don't open a public
issue for a security problem. Include what you found, how to reproduce it, and which
version (the image tag, or the commit) you ran.

You should get an answer within a week. This is a hobby project with one maintainer, so
fixes go into the next release rather than to older versions.

## What counts

In scope, for example:

- a way for a guest (anyone who can open the page) to do something the house rules or the
  owner PIN should stop, such as getting around a temperature cap or the PIN rate limit;
- anything that reveals the iAqualink username, password, session, serial or owner
  secret, in a response, a log line or an error;
- anything that lets the page or its API send a command the app doesn't offer.

Out of scope, because they are how the app is designed (see "Security notes" and
"Remote access" in the README):

- there is no guest login: anyone who can open the page can run the pool;
- the page must not be port-forwarded to the Internet; put an authenticating proxy in
  front of it instead;
- problems in iAqualink itself, or in iaqualink-py (report those to
  [flz/iaqualink-py](https://github.com/flz/iaqualink-py)).
