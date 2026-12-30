**A sign-in check that did not finish no longer says that you are signed out.** On a busy device the check can run
out of time. **Signed in** and **Auth status** are then unknown until a check finishes, and the app posts no "not
signed in" notice at its start. A sign-in that Codex completed no longer ends with a "sign-in failed" notice only
because the check after it did not finish. An alert on **Signed in** turning off no longer fires for such a check;
to hear about it too, let the alert also react to unknown.
