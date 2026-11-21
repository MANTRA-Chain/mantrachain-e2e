// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.20;
import "@openzeppelin/contracts/token/ERC20/ERC20.sol";

// An ERC20 whose deployer can stop every transfer.
contract FreezableToken is ERC20 {
    address private immutable owner = msg.sender;
    bool public frozen;

    constructor() ERC20("Freezable", "FRZ") {
        _mint(msg.sender, 10 ** 24);
    }

    function setFrozen(bool frozen_) external {
        require(msg.sender == owner, "not owner");
        frozen = frozen_;
    }

    function _update(address from, address to, uint256 value) internal override {
        require(!frozen, "frozen");
        super._update(from, to, value);
    }
}
