"""The scripts for the shells; they hold no names, every Tab asks ``umsasurf`` itself."""

BASH_SCRIPT = r"""# Tab completion of umsasurf for bash 4.4 or later, in ~/.bashrc:
#   . <(umsasurf completion bash)
_umsasurf() {
    local answer
    COMPREPLY=()
    answer=$(umsasurf __complete bash "${COMP_LINE:0:COMP_POINT}" "$2" 2>/dev/null)
    case $answer in
        '') ;;
        :files) compopt -o default ;;
        :folders) compopt -o dirnames ;;
        *)
            mapfile -t COMPREPLY <<<"$answer"
            # behind the name of a list its sets follow
            [[ $answer == */ ]] && compopt -o nospace
            ;;
    esac
}
complete -F _umsasurf umsasurf
"""

ZSH_SCRIPT = r"""# Tab completion of umsasurf for zsh, in ~/.zshrc, behind compinit when it is there:
#   . <(umsasurf completion zsh)
# macOS does not load the completion system by itself
if (( ! $+functions[compdef] )); then
    autoload -Uz compinit
    # -i: a folder others can write to is left out, not asked about at every start
    compinit -i
fi
_umsasurf() {
    local line word
    local -a answer full open
    answer=("${(@f)$(umsasurf __complete zsh "${(@Q)words[2,CURRENT-1]}" "${(Q)PREFIX}" 2>/dev/null)}")
    case $answer[1] in
        '') return 1 ;;
        :files | :folders)
            compset -P '--*='
            if [[ $answer[1] == :files ]]; then _files; else _files -/; fi
            return
            ;;
    esac
    for line in $answer; do
        word=${line%%$'\t'*}
        line=${word//:/\\:}:${line#*$'\t'}
        # behind the name of a list its sets follow
        if [[ $word == */ ]]; then open+=("$line"); else full+=("$line"); fi
    done
    _describe -t values umsasurf full -- open -S ''
}
compdef _umsasurf umsasurf
"""

FISH_SCRIPT = r"""# Tab completion of umsasurf for fish:
#   umsasurf completion fish > ~/.config/fish/completions/umsasurf.fish
function __umsasurf_complete
    set -l words (commandline -opc)
    set -l typed (string unescape -- (commandline -ct))
    set -l answer (umsasurf __complete fish $words[2..] "$typed" 2>/dev/null)
    set -l option (string match -r '^--[^=]*=' -- "$typed")
    set -l path (string replace -r '^--[^=]*=' '' -- "$typed")
    switch "$answer[1]"
        case :files
            printf '%s\n' "$option"(__fish_complete_path "$path")
        case :folders
            printf '%s\n' "$option"(__fish_complete_directories "$path")
        case '*'
            printf '%s\n' $answer
    end
end
complete -c umsasurf -f -a '(__umsasurf_complete)'
"""

SCRIPTS = {'bash': BASH_SCRIPT, 'zsh': ZSH_SCRIPT, 'fish': FISH_SCRIPT}
