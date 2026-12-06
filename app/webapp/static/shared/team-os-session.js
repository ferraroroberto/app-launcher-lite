/* Which live sessions are Team OS skill sessions, and what a skill session is called.
 *
 * A skill launch starts Copilot in the Team OS folder under the skill's name
 * (routers/team_os.py), so a session is a skill's when its folder is that
 * folder and its name is the skill's. Pure functions on the polled session
 * list, so the Coding tab's titles and the Team OS tab's running list agree.
 */

// One comparable form of a folder path: forward slashes, no trailing slash, case folded (Windows).
export function normalizeDir(path) {
  return String(path || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

export function isTeamOsSession(session, teamOsDir) {
  const dir = normalizeDir(teamOsDir);
  return !!dir && normalizeDir(session && session.project_dir) === dir;
}

// The skill, then the first words of the request typed into it ("standup — plan Friday");
// the bare skill name until a request has been typed.
export function teamOsSessionTitle(session) {
  const name = String((session && session.name) || '').trim();
  const prompt = String((session && session.prompt_title) || '').trim();
  if (!prompt || prompt.toLowerCase() === name.toLowerCase()) return name;
  return name ? name + ' — ' + prompt : prompt;
}

// The sessions of the Team OS folder that are still up.
export function liveTeamOsSessions(sessions, teamOsDir) {
  return (sessions || []).filter(function (s) {
    return s.alive !== false && isTeamOsSession(s, teamOsDir);
  });
}
