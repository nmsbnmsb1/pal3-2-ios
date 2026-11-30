#!/bin/bash
# Keep compiler outputs usable immediately on a macOS shared filesystem.
set -eu
arguments=("$@")
destination=
source_file=
mode=link
for ((i = 0; i < ${#arguments[@]}; i++)); do
    case "${arguments[i]}" in
        -c) mode=compile ;;
        -E|-S|-M|-MM|-fsyntax-only) mode=other ;;
        -o)
            output_index=$((i + 1))
            destination="${arguments[output_index]}"
            ((i += 1))
            ;;
        *.c|*.cc|*.cpp|*.m|*.mm|*.o) source_file="${arguments[i]}" ;;
    esac
done
compiler="${0##*/}"
compiler="${compiler#pal3-host-}"
sdk="${PAL3_COMPILER_SDK:-iphoneos}"
if [[ "$mode" == compile && "$destination" != - ]]; then
    if [[ -n "$destination" ]]; then
        arguments[output_index]=-
    elif [[ -n "$source_file" ]]; then
        destination="${source_file##*/}"
        destination="${destination%.*}.o"
        arguments+=(-o -)
    fi
    if [[ -n "$destination" ]]; then
        xcrun --sdk "$sdk" "$compiler" "${arguments[@]}" > "$destination" || {
            rm -f "$destination"
            exit 1
        }
        exit 0
    fi
fi
exec xcrun --sdk "$sdk" "$compiler" "$@"
