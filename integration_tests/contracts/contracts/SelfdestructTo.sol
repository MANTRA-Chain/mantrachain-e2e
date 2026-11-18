// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.13;

contract SelfdestructTo {
    function destroy(address payable beneficiary) public {
        selfdestruct(beneficiary);
    }
}
