## Bug 1: A pending transfer can be approved after the registration has been withdrawn
**Steps to reproduce** (from the seeded state)
1. Log in as `carol`, open http://indico-qa.test:18080/event/1/registrations/1/ and register (choose any option for "Participant list").
2. On the summary page click "Transfer my seat" and request a transfer to Zed Nomad, zed@example.org.
3. Log in as `manager`, open the management details page of Carol's registration (/event/1/manage/registration/1/registrations/<id>/) and click "Withdraw", confirm. The registration is now "withdrawn"; the "Seat transfer requested" box with Approve/Reject is still displayed.
4. Click Approve and confirm (or POST /event/1/manage/registration/1/transfers/<transfer_id>/approve).
**Expected** Only a completed registration can be transferred (ticket: "A registrant whose registration is completed can … ask to transfer"). Once the registration is withdrawn, its pending request should not be approvable (refused, or no longer offered).
**Observed** The approval succeeds (HTTP 200, "success"). The withdrawn registration now carries Zed Nomad's name/email and the request is shown approved. Carol and Zed are emailed that the seat was transferred, although the registration is withdrawn.
