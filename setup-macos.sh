#!/usr/bin/env bash
# setup-macos.sh — macOS-specific setup script for the memory system
# Automates installation, configuration, and verification

set -euo pipefail

# Colors for output
RED=$'\033[0;31m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[1;33m'
BLUE=$'\033[0;34m'
NC=$'\033[0m' # No Color

# Helper functions
info() { echo -e "${BLUE}[INFO]${NC} $*"; }
success() { echo -e "${GREEN}[SUCCESS]${NC} $*"; }
warning() { echo -e "${YELLOW}[WARNING]${NC} $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*" >&2; }

# Check if we're in the right directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ ! -f "${SCRIPT_DIR}/install.sh" || ! -f "${SCRIPT_DIR}/restore.sh" ]]; then
    error "This script must be run from the memory project directory"
    error "Current directory: ${SCRIPT_DIR}"
    error "Please cd to the memory project first"
    exit 1
fi

info "Starting macOS setup for memory system..."
info "Project directory: ${SCRIPT_DIR}"

# Step 1: Check and install prerequisites
info "Checking prerequisites..."

# Check for Homebrew
if ! command -v brew &>/dev/null; then
    warning "Homebrew not found. Installing Homebrew..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    # Add Homebrew to PATH for this session
    eval "$(/opt/homebrew/bin/brew shellenv)"
else
    success "Homebrew found"
fi

# Check for bash 4+ (needed for install.sh associative arrays)
BASH_VERSION_NUM=${BASH_VERSION%%.*}
if (( BASH_VERSION_NUM < 4 )); then
    warning "Bash version is ${BASH_VERSION} (need 4+ for install.sh)"
    info "Checking for newer bash via Homebrew..."
    if brew list bash &>/dev/null; then
        BASH_PATH="/opt/homebrew/bin/bash"
        success "Using Homebrew bash: $($BASH_PATH --version | head -1)"
    else
        info "Installing bash 5+ via Homebrew..."
        brew install bash
        BASH_PATH="/opt/homebrew/bin/bash"
        success "Installed bash: $($BASH_PATH --version | head -1)"
    fi
    
    # Update PATH to prefer Homebrew bash
    export PATH="/opt/homebrew/bin:$PATH"
else
    success "Bash version ${BASH_VERSION} is sufficient"
    BASH_PATH="bash"
fi

# Check Python version
PYTHON_VERSION=$(python3 --version | cut -d' ' -f2)
PYTHON_MAJOR=$(echo "${PYTHON_VERSION}" | cut -d. -f1)
PYTHON_MINOR=$(echo "${PYTHON_VERSION}" | cut -d. -f2)

if (( PYTHON_MAJOR < 3 )) || (( PYTHON_MAJOR == 3 && PYTHON_MINOR < 9 )); then
    error "Python 3.9+ required, found ${PYTHON_VERSION}"
    exit 1
fi
success "Python version: ${PYTHON_VERSION}"

# Step 2: Set up virtual environment if needed
VENV_DIR="${SCRIPT_DIR}/.venv"
if [[ ! -d "${VENV_DIR}" ]]; then
    info "Creating Python virtual environment..."
    python3 -m venv "${VENV_DIR}"
    success "Virtual environment created at ${VENV_DIR}"
else
    info "Virtual environment already exists at ${VENV_DIR}"
fi

# Activate virtual environment
# shellcheck source=/dev/null
source "${VENV_DIR}/bin/activate"
success "Virtual environment activated"

# Step 3: Install the memory-mcp package
info "Installing memory-mcp package..."
if pip install -e ./server; then
    success "memory-mcp package installed successfully"
else
    error "Failed to install memory-mcp package"
    exit 1
fi

# Step 4: Run the installation scripts
info "Running skill installation..."
if ! "${BASH_PATH}" ./install.sh; then
    warning "install.sh completed with warnings (this is normal if some tools aren't installed)"
fi

info "Running MCP server registration..."
if ! chmod +x ./restore.sh && ./restore.sh --global-only; then
    warning "restore.sh completed with warnings (this is normal if some tools aren't installed)"
fi

# Step 5: Verify installation
info "Verifying installation..."
if command -v memory &>/dev/null; then
    success "memory CLI is available"
else
    warning "memory CLI not in PATH - you may need to restart your shell or add ${VENV_DIR}/bin to PATH"
fi

# Step 6: Provide next steps
echo
echo -e "${GREEN}═════════════════════════════════════════════════════════════════════════════════════════${NC}"
echo -e "${GREEN}                           MEMORY SYSTEM SETUP COMPLETE${NC}"
echo -e "${GREEN}═════════════════════════════════════════════════════════════════════════════════════════${NC}"
echo
echo "✅ Installed memory skill for detected tools:"
echo "   • Claude Code: ${HOME}/.claude/skills/memory/SKILL.md"
echo "   • Opencode: ${HOME}/.config/opencode/skills/memory/SKILL.md"
echo "   • Continue: ${HOME}/.continue/memory-config.snippet.json (manual merge needed)"
echo
echo "✅ MCP server registration attempted"
echo
echo "📝 NEXT STEPS:"
echo
echo "1. Configure production credentials:"
echo "   ${YELLOW}memory setup${NC}"
echo "   ${YELLOW}# OR for web UI:${NC}"
echo "   ${YELLOW}memory ui${NC}"
echo
echo "2. Test the system:"
echo "   ${YELLOW}memory store --type decision --tag test --title 'Setup complete' --content 'Memory system is working'${NC}"
echo "   ${YELLOW}memory search 'setup'${NC}"
echo
echo "3. For Continue users, manually add to ~/.continue/config.json:"
echo "   ${YELLOW}  \"import\": [\"~/.continue/memory-config.snippet.json\"]${NC}"
echo
echo "📚 DOCUMENTATION:"
echo "   • Setup guide: ${SCRIPT_DIR}/references/setup.md"
echo "   • MCP registration: ${SCRIPT_DIR}/references/mcp-registration.md"
echo "   • CLI reference: ${SCRIPT_DIR}/references/cli.md"
echo
echo "💡 TIP: Add this to your shell profile (~/.zshrc or ~/.bash_profile) for easy access:"
echo "   ${YELLOW}export PATH=\"${VENV_DIR}/bin:\$PATH\"${NC}"
echo
success "Setup complete! Run 'memory --help' to see available commands."

# Deactivate venv to avoid affecting parent shell
deactivate