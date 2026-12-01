Add-Type -AssemblyName System.Speech

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$outDir = Join-Path $root 'voiceover'
New-Item -ItemType Directory -Path $outDir -Force | Out-Null

$lines = @(
    @{ Name = 'scene01'; Text = 'Good work gets buried in chat. LocalPalace gives local AI a place to keep it, and a way to find it again.' },
    @{ Name = 'scene02'; Text = 'Small local models can run into tool support and context limits. LocalPalace brings memory, inference, and a tool harness into one local workflow.' },
    @{ Name = 'scene03'; Text = 'Think of memory as a palace. Wings hold projects, rooms group topics, and drawers keep messages. Chat, Palace, Search, and Harness give you ways to work with it.' },
    @{ Name = 'scene04'; Text = 'Here is a real no LLM run. LocalPalace echoes a message and stores both sides of the turn. Then a keyword search for next steps returns the original user message and the echo. This shows echo mode, not an Ollama answer. With Ollama, chat can use a local model.' },
    @{ Name = 'scene05'; Text = 'The combination is the point. SQLite stores conversations and memory locally. The harness offers four real tools: execute a command, read a file, write a file, and list a directory. When context fills, older history can be summarized while recent messages stay verbatim.' },
    @{ Name = 'scene06'; Text = 'Start with the README. Try the no LLM example, then connect local Ollama when you want model chat. Explore LocalPalace.' }
)

$synth = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$voice = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Name -eq 'Microsoft Zira Desktop' } | Select-Object -First 1
if (-not $voice) { throw 'Microsoft Zira Desktop is not installed.' }
$synth.SelectVoice('Microsoft Zira Desktop')
$synth.Rate = 0
$synth.Volume = 82

try {
    foreach ($line in $lines) {
        $wav = Join-Path $outDir ($line.Name + '.wav')
        $synth.SetOutputToWaveFile($wav)
        $synth.Speak($line.Text)
        $synth.SetOutputToNull()
        Write-Output "VOICE $($line.Name) $wav"
    }
}
finally {
    $synth.Dispose()
}
