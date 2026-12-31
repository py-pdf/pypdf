# Security Policy

## Supported Versions

Security fixes are applied to the latest version.

## Reporting a Vulnerability

* Please have a look at our [corresponding user documentation](https://pypdf.readthedocs.io/en/stable/user/security.html),
  which includes some information about possibly invalid reports.
* Respect our [AI policy](https://github.com/py-pdf/pypdf/blob/main/CONTRIBUTING.md#ai-policy).
* Reported issues we are unable to reproduce due to an invalid or missing proof-of-concept might be closed directly.
* Recommendations regarding possible fixes are highly appreciated.
* If you propose to add limits, please tell us which you would propose and why.
* If you provide a fix, please make sure it is self-explanatory and can actually be executed.
* Please remain available for further requests from our side.
* Issues related to vulnerable OS or third-party libraries, as well as improper library usage
  from our users, are usually not considered security issues on our side.
* **Pure performance issues** should be reported publicly.

The actual reporting process depends on the severity of the issue.
If you are unsure, please use the approach for critical issues.

### Critical Issues and Issues affecting Third-Party Code

If you have found a potential security issue with a **high impact/severity**,
please report it using the
[private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
feature of GitHub to automatically inform all relevant team members.
Otherwise, please get in touch with stefan6419846 through e-mail
(current maintainer, address in GitHub profile).

The same applies to issues where **third-party code** is involved.
This usually means that either potential issues in our dependencies need
to be updated as well, or that coordinate disclosure for multiple
libraries with the same issues is requested.

We will try to find a fix in a timely manner and then issue a security
advisory together with the update via GitHub, as well as requesting a CVE
([example](https://github.com/py-pdf/pypdf/security/advisories/GHSA-xcjx-m2pj-8g79)).

If you do not get a reaction on the initial report within 30 days, please open a
public issue on GitHub. Please look for pinned issues first, which might be used
to indicate special cases like a
[summer of bliss](https://daniel.haxx.se/blog/2026/06/15/curl-summer-of-bliss/).

### Other Issues

All other security issues should be reported publicly on GitHub, using the existing
template.

Reporting incomplete issues or not using the provided templates might lead to your
issue being closed directly.

Once a fix has been approved and merged, the next release will contain the
corresponding fix. Together with the release, a security advisory will be created
via GitHub, and a CVE will be requested
([example](https://github.com/py-pdf/pypdf/security/advisories/GHSA-xcjx-m2pj-8g79)).
