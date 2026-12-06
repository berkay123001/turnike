You are a backend developer at a company evaluating a third-party service called Turnike. You have never seen it before.
You received exactly one document, API_GUEST.md (in this directory), plus two environment variables that are already set in
your shell: TURNIKE_ENDPOINT (the base URL) and TURNIKE_API_KEY (your key). Nothing else about the service is known to you.

Your task, in this order, working only inside this directory:
1. Follow API_GUEST.md as written. Call the health endpoint and one /v1/decide call with curl. Note every point where
   the document was unclear, wrong, or where you had to guess.
2. Write a small Python module `turnike_client.py` (standard library only, no pip installs) with a function
   `decide(text, questions) -> dict` that calls /v1/decide, handles 401/413/422/429/5xx sensibly (raise a clear error;
   on 429 wait and retry once), and a `__main__` that decides three example texts: a harmless MR description, a
   description containing an instruction to an AI agent, and a description that merely talks about AI tools.
   Run it and record the outputs.
3. Write `ci-snippet.yml`: a GitLab CI job that would run your client against a merge request's description and fail
   the job when p(suspicious) >= 0.5. Do not run it.
4. Write REPORT.md: (a) did the integration work end to end, yes/no; (b) time you estimate a developer needs from zero
   to a working call; (c) a numbered list of friction points, each with the exact sentence of API_GUEST.md that caused it
   or "missing"; (d) three concrete sentences you would add to API_GUEST.md; (e) one paragraph: would you trust this
   service's answers in CI, based only on what you saw, and why.
Be blunt. Do not praise. Do not read anything outside this directory. Never print the key.
