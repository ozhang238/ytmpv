{
  lib,
  python3,
  yt-dlp,
  ffmpeg-headless,
  deno,
}:
let
  inherit (python3.pkgs) buildPythonApplication setuptools flask waitress argon2-cffi;
  version = let
    line = lib.findFirst
      (l: lib.hasPrefix "__version__" l)
      ""
      (lib.splitString "\n" (builtins.readFile ../ytmpv/__init__.py));
  in
    lib.removeSuffix "\"" (lib.removePrefix "__version__ = \"" line);
in
buildPythonApplication {
  pname = "ytmpv";
  inherit version;

  format = "pyproject";
  src = lib.cleanSource ../.;

  nativeBuildInputs = [ setuptools ];
  build-system = [ setuptools ];
  dependencies = [ flask waitress argon2-cffi ];

  # yt-dlp needs ffmpeg for merging/MP3 extraction and deno for YouTube's
  # JavaScript challenges. Keep them on the wrapped CLI's PATH so the
  # server/worker units do not have to list them separately.
  makeWrapperArgs = [
    "--prefix"
    "PATH"
    ":"
    (lib.makeBinPath [ yt-dlp ffmpeg-headless deno ])
  ];

  doCheck = true;
  checkPhase = ''
    runHook preCheck
    python -m unittest discover -s tests
    runHook postCheck
  '';

  pythonImportsCheck = [ "ytmpv" ];

  meta = {
    description = "Self-hosted YouTube feed, download, and streaming app";
    license = lib.licenses.mit;
    platforms = lib.platforms.unix;
    mainProgram = "ytmpv";
  };
}
