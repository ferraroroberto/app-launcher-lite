"""Lane worktrees: sweep the finished ones, list the ones that still hold work.

* :mod:`src.worktrees.contract`: the Copilot folder's sweep and safe remover,
  run as its own commands. The classes, and every removal, are that folder's;
* :mod:`src.worktrees.facts`: what one leftover holds, and the mark that tells
  whether it has changed since;
* :mod:`src.worktrees.service`: the passes, the owner's Keep and Remove, and
  the section the Board shows.
"""
