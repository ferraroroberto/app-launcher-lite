# Package sync and releases

Some code is shared between projects as versioned packages, today `fleet-ratchets` (the checks a repo's gate runs) and `fleet-helpers` (code a running app imports). They are released from one repo, the package source. This page explains the three things around it in plain words. The full rules are in [package-sync.md](package-sync.md).

## The mirror

The package source can live on two git hosts. Releases are made on one of them. The other holds its own copy of the repo.

The app reads that copy through a checkout of the package source on this computer. The checkout has two git remotes: the source remote, where releases are made, and the second remote, where the copy is.

A copy of the code is not a copy of the releases. The second host can have every commit and still have no release tags and no release files. Publishing fills that gap. The app does not keep the branches of the two hosts in step: that is done outside this page.

The Team mirrors card is a different thing: it copies an app to a team repo, and is explained in [team-mirror.md](../setup/team-mirror.md).

## One setting for this computer

There is one setting, not one per package: one package source checkout and one pair of remotes. It covers every package released from that source, and it is saved on this computer only. It is in Settings > Folders > Package releases.

Left empty, the app fills it in:

- the checkout is the one project folder that holds the release publisher;
- the source remote is `origin`;
- the second remote is the checkout's only remote besides the source.

What was found shows as detected, and you can change it. When nothing or more than one thing fits, the app picks nothing and says why.

## Package sync

**Pins and latest.** A repo that uses a package names one version of it in its requirements file. That line is the pin. Latest is the newest release tag on the package source. A repo whose pin is older is behind.

**Source.** Each row names where the repo gets the package. A repo owned on GitHub uses the GitHub release, and a repo owned on GitLab uses the GitLab package registry. The owner is the repo's own `origin`: a copy on a second host does not count. If the pin line names another place, the row says so.

**To clear.** Each row that is not in order also names the one next step.

**The update bot.** The package source runs a bot that opens a merge request moving a repo's pin. The Packages card shows that request on the repo's row.

**Updating from the card.** Update moves the pin on a branch, installs it, and runs the repo's own gate. It merges only when the gate passes and the release has a changelog entry. Anything it could not establish reads unknown and nothing merges.

**Going live.** Merging changes the repo, not a program already running. A moved `fleet-helpers` pin offers a restart. Nothing restarts until you tap it.

## Publishing releases to the second host

**Check** reads both hosts and shows one row per release:

| State | What it means |
|---|---|
| in sync | the tag and every file are on the second host, as the tag records them |
| missing tag | the second host has no such release tag |
| missing files | the tag is there, a file is not, or its bytes differ |
| different commit | the second host's tag points somewhere else |
| unknown | it could not be established; the row says why |

**Publish** asks once, then checks again. It opens a sheet that shows each release's steps, each with how it stands and how long it took; a step that failed says why. Closing the sheet does not stop the publish: the card shows how far it is and opens the sheet again. It sends the latest release of each package. An older version that a project pins is shown, and goes only by the **Publish** button on its own row. For each release it sends that is missing something it:

1. fetches the tag from the source remote and pushes it where it is missing, never forced;
2. runs the checkout's own publisher as a dry run, from a temporary copy of that tag;
3. runs it for real: it rebuilds the files, compares them with the digests the tag records, and uploads what is missing;
4. reads the files back from the second host. Only then does the row say published.

**Repair** is for a release that reads unknown because the second host lists its files without digests, so nothing can prove they are the right ones. The host refuses the same version twice, so Repair asks once, then:

1. checks that the checkout's publisher sends digests now, and refuses with what to pull if it does not;
2. rebuilds the files as a dry run, so nothing is deleted for a release that cannot be rebuilt;
3. deletes that one package version on the second host, and nothing else;
4. sends the files again and reads every digest back. Only a full match says published.

Between steps 3 and 4 that version cannot be installed from the second host. If sending fails there, the row reads missing files and Publish sends it again. A release whose tag records no digests cannot be repaired: it needs a new release.

**Refusals.** A tag that already exists and differs is never moved: settle it on the second host by hand. Publish skips a tag that points at another commit and goes on with the rest. A dry run that does not succeed stops that release before anything is uploaded. A publish and an update never run at the same time.

**Sign-in.** The app stores no token for this. git and `glab` use their own sign-in, and the app only reads whether `glab` is logged in. The checkout needs its own `.venv` to run the publisher.
